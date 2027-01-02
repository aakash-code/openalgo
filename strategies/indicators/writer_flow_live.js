/**
 * Writer Flow on the chart: what option writers did at each strike, through
 * the day, drawn where it happened.
 *
 * A strike is a price and the record is minute by minute, so the picture lines
 * up with the candles without any translation:
 *
 * - Behind the candles, a band at each strike price, one cell per step. Green
 *   is flow that helps the underlying (call writers covering, put writers
 *   adding), red is flow that weighs on it (call writers adding, put writers
 *   covering). The stronger the colour, the more open interest moved.
 * - At the right edge, each strike's current streak: a bar as long as the open
 *   interest it has moved, coloured the same way, with how many minutes it has
 *   run. Hover a strike for the reading in words, or a block of the heat
 *   map for that minute's call and put readings and the open interest moved.
 * - Diamonds where a writing or covering streak reached 10, 15 and 20 minutes.
 *
 * Writer Flow Totals, in its own pane: the call and put open interest change
 * since the record began, and the net of the two for every bar.
 *
 * Everything comes from /writerflow/api/flow, which reads the OI Flow
 * recorder's database (OI_FLOW_RECORDER_ENABLED in .env). Opening the chart
 * makes no broker call. Separate from the OI Profile; neither reads the other.
 *
 * Strikes sit at their own price, so on a futures chart, which trades at a
 * premium to the index, the bands sit that premium below where an index chart
 * would put them. The index chart is the one these read best on.
 */

const RED = '#ef4444'
const GREEN = '#22c55e'
const NEUTRAL = '#94a3b8'
const TOOLTIP_BG = 'rgba(23, 23, 23, 0.94)'
const TOOLTIP_FG = '#f8fafc'
const HOVER_ID = 'writer-flow-strike:'

// What the Writer Flow Totals pane shows, for its "?" help.
const TOTALS_HELP_ID = 'writer-flow-totals-help'
const HELP_RADIUS_PX = 7
export const TOTALS_HELP = (unit) => [
  `Writer Flow Totals: open interest added since the record began today, on the strikes Writer Flow watches (${unit === 'lots' ? 'lots' : 'lakh'}).`,
  'Red line: call OI added (rising: writers usually building resistance above). Green line: put OI added (rising: support building below).',
  'Bars, this candle only: put OI added minus call OI added. Green leans bullish, red bearish. Own scale: compare colours, not heights.',
  'Open interest only, not who added it. A strike that enters the watched range later counts from then, so a strong trend reads low.',
]

function helpSpot(rc) {
  return { cx: rc.plotWidth - 14, cy: 12 }
}

function wrapText(c, text, maxPx, dpr) {
  const words = String(text).split(' ')
  const lines = []
  let line = ''
  for (const w of words) {
    const next = line ? `${line} ${w}` : w
    if (line && c.measureText(next).width / dpr > maxPx) {
      lines.push(line)
      line = w
    } else {
      line = next
    }
  }
  if (line) lines.push(line)
  return lines
}

/** The "?" mark, and while it is hovered the note under it. */
export function drawTotalsHelp(c, rc, open, unit) {
  const dpr = rc.dpr || 1
  const { cx, cy } = helpSpot(rc)
  c.save()
  c.globalAlpha = open ? 1 : 0.7
  c.strokeStyle = rc.theme?.axisText || NEUTRAL
  c.fillStyle = rc.theme?.axisText || NEUTRAL
  c.lineWidth = Math.max(1, dpr)
  c.beginPath()
  c.arc(cx * dpr, cy * dpr, HELP_RADIUS_PX * dpr, 0, Math.PI * 2)
  c.stroke()
  c.font = `bold ${10 * dpr}px sans-serif`
  c.textAlign = 'center'
  c.textBaseline = 'middle'
  c.fillText('?', cx * dpr, (cy + 0.5) * dpr)
  if (open) {
    const fontPx = 10.5
    const pad = 6
    // Wide and short: a study pane is often only about 100 px tall, and
    // anything drawn past its edge is cut off.
    const width = Math.max(160, Math.min(760, rc.plotWidth - 40))
    c.font = `${fontPx * dpr}px sans-serif`
    c.textAlign = 'left'
    c.textBaseline = 'top'
    const paras = TOTALS_HELP(unit)
    const rows = []
    paras.forEach((p, i) => {
      wrapText(c, p, width, dpr).forEach((l, k) => rows.push({ l, bold: i === 0 && k === 0 }))
    })
    const lineH = fontPx + 2
    const h = rows.reduce((s, r) => s + (r.gap ? 4 : lineH), 0) + pad * 2
    const x = Math.max(4, cx + HELP_RADIUS_PX - (width + pad * 2))
    // Under the mark, or above it when the pane is too short to hold it: the
    // pane's own height clips anything drawn past its bottom.
    const y = Math.max(2, Math.min(cy + HELP_RADIUS_PX + 4, rc.plotHeight - h - 2))
    c.globalAlpha = 1
    c.fillStyle = TOOLTIP_BG
    c.beginPath()
    c.roundRect(x * dpr, y * dpr, (width + pad * 2) * dpr, h * dpr, 4 * dpr)
    c.fill()
    c.fillStyle = TOOLTIP_FG
    let ty = y + pad
    for (const r of rows) {
      if (r.gap) {
        ty += 4
        continue
      }
      c.font = `${r.bold ? 'bold ' : ''}${fontPx * dpr}px sans-serif`
      c.fillText(r.l, (x + pad) * dpr, ty * dpr)
      ty += lineH
    }
  }
  c.restore()
}
const EVENT_ID = 'writer-flow-event:'
// A heat-map block under the pointer: `${HEAT_ID}${day}:${strike index}:${step}`.
const HEAT_ID = 'writer-flow-heat:'
// The reading of each block, as the server codes it (writer_flow_service.CLASS_CODE).
const CLASS_OF = { W: 'writing', C: 'covering', B: 'buying', U: 'unwinding', A: 'adding', R: 'reducing', S: 'steady' }
// Readings in which open interest went down; the heat value carries only its size.
const OI_DOWN = new Set(['covering', 'unwinding', 'reducing'])
const REFRESH_MS = 60 * 1000
const SETTINGS_POLL_MS = 1000
// A symbol that is not recorded yet starts recording only once the chart has
// stayed on it this long. Flicking through ten stocks would otherwise start
// ten recordings and some 600 history calls to the broker, for symbols looked
// at for a second each.
const START_AFTER_MS = 15 * 1000

// How each reading is said to a trader. `bias` comes from the server: +1 helps
// the underlying, -1 weighs on it, 0 says nothing about direction.
const READING = {
  writing: 'writers adding',
  covering: 'writers covering',
  buying: 'buyers adding',
  unwinding: 'buyers exiting',
  adding: 'open interest rising',
  reducing: 'open interest falling',
  steady: 'no change',
}

function formatLakh(value) {
  const n = Number(value) || 0
  const sign = n > 0 ? '+' : n < 0 ? '-' : ''
  const abs = Math.abs(n)
  if (abs >= 1e7) return `${sign}${(abs / 1e7).toFixed(2)}Cr`
  if (abs >= 1e5) return `${sign}${(abs / 1e5).toFixed(2)}L`
  if (abs >= 1e3) return `${sign}${(abs / 1e3).toFixed(1)}K`
  return `${sign}${Math.round(abs)}`
}

// One colour per action, so call writers adding and put writers adding are
// never the same green or red at a glance. Calls warm and cold (red adding,
// sky blue covering), puts green and amber; buyers violet and pink; a move
// with no premium change grey.
const ACTION_COLORS = {
  'CE:writing': '#ef4444',
  'CE:covering': '#38bdf8',
  'PE:writing': '#22c55e',
  'PE:covering': '#f59e0b',
  buying: '#a78bfa',
  unwinding: '#f472b6',
  adding: '#64748b',
  reducing: '#64748b',
}

// The legend, in the order a trader reads it.
const LEGEND = [
  ['CE:writing', 'Call writers adding'],
  ['CE:covering', 'Call writers covering'],
  ['PE:writing', 'Put writers adding'],
  ['PE:covering', 'Put writers covering'],
  ['buying', 'Buyers adding'],
  ['unwinding', 'Buyers exiting'],
  ['adding', 'OI moving, side unclear'],
]

// The words on a streak bar: who, what, how long. "Call cover 8m".
const SHORT = {
  writing: 'write',
  covering: 'cover',
  buying: 'buy',
  // "Buyers exiting" in the legend; a bare "exit" read as writers leaving.
  unwinding: 'buyer exit',
  adding: '+OI',
  reducing: '-OI',
}

function actionColor(side, cls) {
  return ACTION_COLORS[`${side}:${cls}`] ?? ACTION_COLORS[cls] ?? NEUTRAL
}

// Open interest as the broker quotes it: lakh quantity on NSE and BSE, lots
// on MCX (the server reads which from the data, oi_unit). Never "contracts":
// the exchange counts one lot as one contract, 65 times fewer for NIFTY.
function formatOi(value, unit) {
  if (unit !== 'lots') return formatLakh(value)
  const n = Math.round(Number(value) || 0)
  return `${n > 0 ? '+' : ''}${n.toLocaleString('en-IN')} lots`
}

function biasColor(bias) {
  return bias > 0 ? GREEN : bias < 0 ? RED : NEUTRAL
}

/** The chart's own symbol is the default: NIFTY30OCT25FUT -> NIFTY. */
function resolveUnderlying(settings, symbol) {
  const typed = String(settings.underlying ?? '').trim().toUpperCase()
  if (typed) return typed.replace(/[^A-Z0-9&-]/g, '')
  return String(symbol ?? '')
    .toUpperCase()
    .replace(/\d{2}[A-Z]{3}\d{2}FUT$/, '')
    .replace(/\d{2}[A-Z]{3}\d{2}[\d.]*(?:CE|PE)$/, '')
    .replace(/[^A-Z0-9&-]/g, '')
}

function stepOf(settings) {
  const s = String(settings.step ?? 'auto')
  return ['auto', '60', '180', '300'].includes(s) ? s : 'auto'
}

/** How premiums are read: net of the underlying's move (default) or raw. */
function readOf(settings) {
  const r = String(settings.read ?? 'net')
  return r === 'raw' || r === 'trades' ? r : 'net'
}

/**
 * One request per underlying and step, shared by every instance and both
 * indicators: the heatmap and the totals pane on one chart, or two charts of
 * NIFTY, ask the server once a beat between them. Bounded, oldest dropped.
 */
const answers = new Map()
// The loader's server-event listener (lib/serverEvents.ts), if this OpenAlgo
// has one. The server announces each recorded minute with UPDATE_EVENT, and an
// open chart fetches it at once instead of at its next 60-second poll.
let onServerEvent = null
const UPDATE_EVENT = 'writer_flow_update'
const ANSWERS_MAX = 8

function fetchFlow(underlying, step, maxAgeMs, exchange = '', read = 'net') {
  const url =
    `/writerflow/api/flow?underlying=${encodeURIComponent(underlying)}` +
    `&step=${encodeURIComponent(step)}&all_strikes=1&read=${read}` +
    // The chart's own exchange: an underlying it shows that is not being
    // recorded yet starts recording, with the day so far filled from history.
    (exchange ? `&exchange=${encodeURIComponent(exchange)}` : '')
  return fetchShared(`${underlying}|${step}|${exchange}|${read}`, url, maxAgeMs)
}

/** The option levels for an underlying: read from the record, never starts one. */
function fetchLevels(underlying, _step, maxAgeMs) {
  return fetchShared(
    `levels|${underlying}`,
    `/writerflow/api/levels?underlying=${encodeURIComponent(underlying)}`,
    maxAgeMs,
  )
}

function fetchShared(key, url, maxAgeMs) {
  const held = answers.get(key)
  if (held && (held.promise || Date.now() - held.at < maxAgeMs)) return held.promise || Promise.resolve(held.body)
  const promise = fetch(url, { credentials: 'same-origin' })
    .then(async (res) => {
      const body = await res.json().catch(() => null)
      if (!body) throw new Error('unreadable answer')
      return body
    })
    .then((body) => {
      answers.delete(key)
      answers.set(key, { at: Date.now(), body, promise: null })
      while (answers.size > ANSWERS_MAX) answers.delete(answers.keys().next().value)
      return body
    })
    .catch((err) => {
      answers.delete(key)
      throw err
    })
  answers.set(key, { at: 0, body: null, promise })
  return promise
}

/** Drops every shared answer. For tests, which each expect a cold start. */
export function forgetFlowAnswers() {
  answers.clear()
  pastAnswers.clear()
}

// ---------------------------------------------------------- past sessions
//
// A finished session never changes, so each past day is asked for once per
// page and kept (bounded), never polled. It is asked without the chart's
// exchange: reading a past day must never start a recording.

const pastAnswers = new Map()
const PAST_MAX = 40

function fetchFlowDay(underlying, step, read, date, exchange = '') {
  const key = `${underlying}|${step}|${read}|${date}`
  const held = pastAnswers.get(key)
  if (held) return held
  // rebuild=1: a day nobody recorded is rebuilt from broker history in the
  // background, and answered { rebuilding: true } until it is there.
  const url =
    `/writerflow/api/flow?underlying=${encodeURIComponent(underlying)}` +
    `&step=${encodeURIComponent(step)}&all_strikes=1&read=${read}&date=${date}` +
    `&rebuild=1${exchange ? `&exchange=${encodeURIComponent(exchange)}` : ''}`
  const promise = fetch(url, { credentials: 'same-origin' })
    .then(async (res) => [res, await res.json().catch(() => null)])
    .then(([res, body]) => {
      if (body && body.status === 'success') return { body }
      // Not cached while it is being rebuilt, so the next look asks again.
      // Nor is a day the server failed to read: that says nothing of the day.
      if (body?.rebuilding || !body || res.status >= 500) pastAnswers.delete(key)
      return { body: null, rebuilding: Boolean(body?.rebuilding), message: body?.message || '', closed: /No session/.test(body?.message || '') }
    })
    .catch(() => {
      pastAnswers.delete(key) // a network failure is asked again next time
      return { body: null, rebuilding: false, message: '' }
    })
  pastAnswers.set(key, promise)
  while (pastAnswers.size > PAST_MAX) pastAnswers.delete(pastAnswers.keys().next().value)
  return promise
}

/** Weekdays before today, newest first: the sessions to try (a holiday answers "No session"). */
function weekdaysBefore(count) {
  const out = []
  const d = new Date(Date.now() + 5.5 * 3600 * 1000)
  d.setUTCHours(0, 0, 0, 0)
  while (out.length < count) {
    d.setUTCDate(d.getUTCDate() - 1)
    const wd = d.getUTCDay()
    if (wd !== 0 && wd !== 6) out.push(d.toISOString().slice(0, 10))
  }
  return out
}

function sessionsOf(settings, max) {
  if (settings.history !== true) return 1
  const n = Math.floor(Number(settings.sessions) || 1)
  return Math.max(1, Math.min(max, n))
}

function dayLabel(date) {
  const d = new Date(`${date}T00:00:00Z`)
  return `${d.getUTCDate()} ${d.toLocaleString('en-IN', { month: 'short', timeZone: 'UTC' })}`
}

/**
 * Keeps the past sessions a study asks for (Sessions minus today) loaded:
 * `apply(days)` receives them oldest first, as [{ date, body }], each body
 * null when that day was not recorded. Loaded one after another, so the
 * server's record is read one day at a time.
 */
function watchPastDays(ctx, max, apply) {
  let cancelled = false
  let watched = ''
  let retryAt = 0
  const check = async () => {
    const settings = ctx.settings()
    const underlying = resolveUnderlying(settings, ctx.symbol?.())
    const want = sessionsOf(settings, max) - 1
    const exchange = String(ctx.dataContext?.()?.exchange ?? '').toUpperCase().replace(/[^A-Z_]/g, '')
    // With the day: a chart left open overnight has one more past session.
    const key = `${underlying}|${stepOf(settings)}|${readOf(settings)}|${want}|${weekdaysBefore(1)[0]}`
    // A day still being rebuilt is asked again every 30 seconds.
    if (key === watched && !(retryAt && Date.now() >= retryAt)) return
    // Another underlying's days go at once, not when the first of these arrives.
    if (watched && watched.split('|')[0] !== underlying) apply([])
    watched = key
    retryAt = 0
    if (!underlying || want <= 0) {
      apply([])
      return
    }
    const days = []
    let rebuilding = false
    // Up to a few extra weekdays, so a holiday does not cost a session.
    for (const date of weekdaysBefore(want + 4)) {
      if (days.length >= want) break
      const got = await fetchFlowDay(underlying, stepOf(settings), readOf(settings), date, exchange)
      if (cancelled || key !== watched) return
      if (got.closed) continue
      rebuilding = rebuilding || got.rebuilding
      days.unshift({ date, body: got.body, rebuilding: got.rebuilding })
      apply([...days])
    }
    if (rebuilding) retryAt = Date.now() + 30000
    if (!days.length) apply([])
  }
  check()
  const timer = setInterval(() => {
    if (!cancelled && !document.hidden) check()
  }, 3000)
  return () => {
    cancelled = true
    clearInterval(timer)
  }
}

/** "3 sessions (25, 26, 27 Nov)" and which asked-for days were not recorded. */
function pastNote(past) {
  if (!past || !past.length) return ''
  const held = past.filter((d) => d.body)
  const building = past.filter((d) => !d.body && d.rebuilding).map((d) => dayLabel(d.date))
  const missing = past.filter((d) => !d.body && !d.rebuilding).map((d) => dayLabel(d.date))
  const shown = held.length ? `, ${held.length + 1} sessions (from ${dayLabel(held[0].date)})` : ''
  const parts = [shown]
  if (building.length) parts.push(`, rebuilding ${building.join(', ')} from history`)
  if (missing.length) parts.push(`, ${missing.join(', ')} not available`)
  return parts.join('')
}

/**
 * The poll loop both indicators share in shape: ask now, ask again every beat
 * while the tab is in front, start over when the underlying or step changes.
 * `apply(body)` receives each answer; `fail(message)` a reason in words;
 * `clear()` is called when the chart moves to another underlying, whose strikes
 * the answer in hand does not describe.
 */
function startPolling(ctx, apply, fail, clear, fetcher = fetchFlow) {
  let cancelled = false
  let timer = null
  let watchedKey = ''
  let keySince = 0
  let startTimer = null

  const keyOf = () => {
    const settings = ctx.settings()
    const exchange = String(ctx.dataContext?.()?.exchange ?? '').toUpperCase().replace(/[^A-Z_]/g, '')
    return `${resolveUnderlying(settings, ctx.symbol?.())}|${stepOf(settings)}|${exchange}|${readOf(settings)}`
  }

  const run = async ({ fresh = false } = {}) => {
    const key = keyOf()
    if (key !== watchedKey) {
      keySince = Date.now()
      if (watchedKey && watchedKey.split('|')[0] !== key.split('|')[0]) clear()
      if (startTimer) clearTimeout(startTimer)
      // Ask once more when the wait is over, so a recording starts then
      // rather than at the next minute's beat.
      startTimer = setTimeout(() => {
        startTimer = null
        if (!cancelled && !document.hidden && keyOf() === watchedKey) run()
      }, START_AFTER_MS + 100)
    }
    watchedKey = key
    const [underlying, step, chartExchange, read] = key.split('|')
    if (!underlying) {
      fail('Choose an underlying in the settings, such as NIFTY.')
      return
    }
    // Until the wait is over the request only reads what is recorded.
    const settled = Date.now() - keySince >= START_AFTER_MS
    const exchange = settled ? chartExchange : ''
    try {
      // A fresh ask follows the server's word that a new minute is in, so a
      // shared answer from moments ago is not good enough.
      const body = await fetcher(underlying, step, fresh ? 0 : REFRESH_MS / 2, exchange, read)
      if (cancelled || key !== watchedKey) return
      if (body.status === 'success') apply(body)
      else if (!settled && chartExchange && body.recorder_enabled)
        fail(`Not recorded yet. Stay on this chart a few seconds and Writer Flow starts recording ${underlying}.`)
      else fail(body.message || 'Nothing recorded for this yet.')
    } catch {
      if (!cancelled) fail('Could not reach OpenAlgo. Trying again in a minute.')
    }
  }

  const beat = () => {
    if (cancelled) return
    if (!document.hidden) run()
    timer = setTimeout(beat, REFRESH_MS)
  }

  const watcher = setInterval(() => {
    if (cancelled || keyOf() === watchedKey) return
    run()
  }, SETTINGS_POLL_MS)

  const onVisible = () => {
    if (!document.hidden) run()
  }
  document.addEventListener('visibilitychange', onVisible)

  // A new minute for this chart's underlying: fetch it now, and push the
  // poll back a full beat, since it would only fetch the same minute again.
  // The poll stays as the safety net for a missed announcement.
  const stopHearing =
    typeof onServerEvent === 'function'
      ? onServerEvent(UPDATE_EVENT, (data) => {
          if (cancelled || document.hidden) return
          if (!data || data.underlying !== watchedKey.split('|')[0]) return
          run({ fresh: true })
          if (timer) clearTimeout(timer)
          timer = setTimeout(beat, REFRESH_MS)
        })
      : null

  run()
  timer = setTimeout(beat, REFRESH_MS)

  return () => {
    cancelled = true
    if (timer) clearTimeout(timer)
    if (startTimer) clearTimeout(startTimer)
    clearInterval(watcher)
    document.removeEventListener('visibilitychange', onVisible)
    stopHearing?.()
  }
}

/** Value of one heatmap cell for the chosen view, signed by bias. */
/** The size that reads as full colour: the 95th percentile, so one outlier does not wash out the rest. */
function heatScale(body, view) {
  const all = []
  const sides = view === 'calls' ? ['ce'] : view === 'puts' ? ['pe'] : ['ce', 'pe']
  for (const side of sides) {
    for (const row of body.heat[side]) {
      for (const v of row) if (v) all.push(Math.abs(v))
    }
  }
  if (!all.length) return 1
  all.sort((a, b) => a - b)
  return all[Math.min(all.length - 1, Math.floor(all.length * 0.95))] || 1
}

function strikeGap(strikes) {
  const gaps = []
  for (let i = 1; i < strikes.length; i++) gaps.push(strikes[i] - strikes[i - 1])
  gaps.sort((a, b) => a - b)
  return gaps.length ? gaps[Math.floor(gaps.length / 2)] : 50
}

function sideText(label, side, unit) {
  if (!side) return `${label}: not recorded`
  if (!side.observed) return `${label}: out of the recorded window since ${side.last_seen ?? '-'}`
  if (side.cls === 'steady') return `${label}: no change for ${Math.round(side.steady_minutes)} min`
  return `${label}: ${READING[side.cls] ?? side.cls} for ${Math.round(side.streak_minutes)} min, ${formatOi(side.streak_oi_change, unit)}`
}

// The pane's right edge, shared by the studies pinned to it. OI Profile holds
// the strip beside the price axis and Writer Flow draws to its left; drawn
// without knowing of each other, Writer Flow's current streaks sat on top of
// the open interest bars and its newest strips ran underneath them. Each
// holder registers a function giving its width for the frame being drawn, so
// the two always agree, keyed by the pane's canvas so charts in a grid never
// move each other. The same few lines live in both files: an indicator is
// loaded on its own and cannot import another.
const RIGHT_EDGE = (globalThis.__oaRightEdge ??= new WeakMap())

// Keyed by the pane, not the canvas: a pane paints its 'bottom' and 'top'
// primitives on two stacked canvases with one parent, so keyed by canvas the
// heatmap and the OI bars never saw each other's hold (23-Nov-2026: today's
// candles sat under the streaks and the status line ran into them).
function edgeKey(canvas) {
  const el = canvas && canvas.canvas
  const pane = el && typeof el === 'object' ? el.parentElement : null
  return pane && typeof pane === 'object' ? pane : canvas
}

// Label columns at the right edge, beside the strips: Option Levels names its
// strikes there, and Confluence Levels reads this to set its own labels and
// note to the left instead of printing over them. Kept apart from RIGHT_EDGE
// on purpose: a strip reads RIGHT_EDGE to place itself, and a label column
// that also counted there would push the strips, which would push it back.
const RIGHT_LABELS = (globalThis.__oaRightLabels ??= new WeakMap())

export function holdRightLabels(canvas, owner, info) {
  const key = edgeKey(canvas)
  let holders = RIGHT_LABELS.get(key)
  if (!holders) RIGHT_LABELS.set(key, (holders = new Map()))
  holders.set(owner, info)
}

export function releaseRightLabels(canvas, owner) {
  RIGHT_LABELS.get(edgeKey(canvas))?.delete(owner)
}

export function holdRightEdge(canvas, owner, widthFor) {
  const key = edgeKey(canvas)
  let holders = RIGHT_EDGE.get(key)
  if (!holders) RIGHT_EDGE.set(key, (holders = new Map()))
  holders.set(owner, widthFor)
}

export function releaseRightEdge(canvas, owner) {
  RIGHT_EDGE.get(edgeKey(canvas))?.delete(owner)
}

// Keep the latest candle clear of the right-edge strips. The studies draw
// over the newest bars otherwise (today's whole session sat under the
// heatmap and the OI bars on 23-Nov-2026). Only while the chart shows the
// latest bar: a trader who has scrolled back into history keeps that view.
// The same lines live in oi_profile_live.js.
export function keepLatestClear(rc, px) {
  const ts = rc?.timeScale
  if (!ts || typeof ts.setRightOffset !== 'function' || !(px > 0)) return
  const spacing = Number(ts.barSpacing) || 0
  const now = Number(ts.rightOffset)
  if (!(spacing > 0) || !Number.isFinite(now) || now < 0) return
  const need = Math.ceil((px + 12) / spacing)
  if (now < need) ts.setRightOffset(need)
}

export function rightEdgeHeld(canvas, rc, except) {
  let px = 0
  for (const [owner, widthFor] of RIGHT_EDGE.get(edgeKey(canvas)) ?? []) {
    if (owner === except) continue
    try {
      px = Math.max(px, Number(widthFor(rc)) || 0)
    } catch {
      // A holder that cannot answer holds nothing this frame.
    }
  }
  return px
}

export default function ({ registerIndicator, nulls, onServerEvent: listen }) {
  onServerEvent = typeof listen === 'function' ? listen : null
  const underlyingInput = {
    key: 'underlying', type: 'text', label: 'Underlying', default: '', group: 'Instrument',
    tooltip: "Left blank, the chart's own symbol is used: NIFTY futures read NIFTY.",
  }
  const stepInput = {
    key: 'step', type: 'select', label: 'Step', default: 'auto', group: 'Instrument',
    tooltip: 'Auto follows how often the exchange updates open interest for this underlying.',
    options: [
      { label: 'Auto', value: 'auto' },
      { label: '1 minute', value: '60' },
      { label: '3 minutes', value: '180' },
      { label: '5 minutes', value: '300' },
    ],
  }

  const historyInput = {
    key: 'history', type: 'boolean', label: 'Load Past Sessions', default: false, group: 'History',
    tooltip: 'On: also draw earlier recorded days, as many as Sessions says. Off: today only, nothing extra is loaded.',
  }
  const sessionsInput = {
    key: 'sessions', type: 'number', label: 'Sessions (today included)', default: 3, min: 1, max: 10, step: 1, group: 'History',
    tooltip: 'Recorded days to draw, today included. Past days are read once from the record and never refreshed.',
  }

  const readInput = {
    key: 'read', type: 'select', label: 'Read Premium', default: 'net', group: 'Instrument',
    options: [
      { value: 'net', label: 'Net of the index move' },
      { value: 'raw', label: 'Raw premium' },
      { value: 'trades', label: 'Trades, net of the index move' },
    ],
    tooltip:
      'Net: a side is judged by its premium move after taking out what the index move alone explains (delta times the index change). On a rally every call premium rises, so the raw premium reads falling call open interest as writers covering even when buyers are the ones leaving. Trades: each side read from who traded at the bid or the offer, with the index move taken out of the lean; for comparing, its forward read is not yet proven better than Net.',
  }

  registerIndicator({
    id: 'writer-flow-live',
    name: 'Writer Flow',
    category: 'Custom',
    placement: 'onchart',
    // Each cell is placed by its own time, so it needs no Timeframe row.
    noTimeframe: true,

    inputs: [
      underlyingInput,
      stepInput,
      readInput,
      historyInput,
      { ...sessionsInput, max: 5, tooltip: 'Recorded days to draw behind the candles, today included (up to 5). Past days are read once and never refreshed; the streaks at the right edge stay today only.' },
      {
        key: 'view', type: 'select', label: 'Show', default: 'both', group: 'Display',
        options: [
          { label: 'Calls and puts', value: 'both' },
          { label: 'Calls only', value: 'calls' },
          { label: 'Puts only', value: 'puts' },
        ],
      },
      { key: 'heatmap', type: 'boolean', label: 'Flow Behind Candles', default: true, group: 'Display' },
      { key: 'streaks', type: 'boolean', label: 'Current Streaks At Right Edge', default: true, group: 'Display' },
      { key: 'events', type: 'boolean', label: 'Streak Markers (10, 15, 20 min)', default: true, group: 'Display' },
      { key: 'opacity', type: 'number', label: 'Flow Opacity (%)', default: 35, min: 10, max: 100, step: 5, group: 'Display' },
      {
        key: 'minStreak', type: 'number', label: 'Label Streaks From (min)', default: 5, min: 1, max: 60, step: 1, group: 'Display',
        tooltip: 'Shorter streaks are drawn without their minutes, so the column stays readable.',
      },
      { key: 'barWidth', type: 'number', label: 'Max Streak Bar Width (px)', default: 110, min: 30, max: 300, step: 10, group: 'Display' },
      {
        key: 'colours', type: 'select', label: 'Streak Colours', default: 'action', group: 'Display',
        tooltip: 'By action: a colour each for call writers adding or covering and put writers adding or covering. By direction: green helps the index, red weighs on it.',
        options: [
          { label: 'By action', value: 'action' },
          { label: 'By direction (green / red)', value: 'direction' },
        ],
      },
      { key: 'legend', type: 'boolean', label: 'Colour Key', default: true, group: 'Display' },
    ],

    // The contract needs one plot; the drawing is the two primitives below.
    plots: [{ key: 'wf', type: 'line', title: 'Writer Flow', style: { visible: false } }],

    calc(bars) {
      return { wf: nulls(new Array(bars.length).fill(NaN)) }
    },

    attach(ctx) {
      // edgeHeld: the right-edge strip another study holds (OI Profile), read
      // on every draw; streaks sit left of it and strips stop at it.
      const state = { body: null, past: [], scale: 1, scaleFor: '', problem: null, updatedAt: 0, edgeHeld: 0, labelW: 0 }
      // A past day's heat scale, worked out once per view (its body never changes).
      const pastScale = (body, view) => {
        body._scales ??= {}
        body._scales[view] ??= heatScale(body, view)
        return body._scales[view]
      }
      let hoverPoint = null
      // Writer Flow's own hold on the right edge: the streak column and its
      // labels, left of whatever OI Profile holds. Without it OI Profile's
      // status line, Max Pain and wall labels printed over the streaks (seen
      // live on NIFTY, 23-Nov-2026, at 1366 and 1600 px).
      const edgeOwner = {}
      let edgeCanvas = null
      const holdEdge = (c) => {
        if (edgeCanvas && edgeCanvas !== c) releaseRightEdge(edgeCanvas, edgeOwner)
        edgeCanvas = c
        holdRightEdge(c, edgeOwner, (frame) => {
          const others = rightEdgeHeld(c, frame, edgeOwner)
          const settings = ctx.settings()
          if (!state.body || settings.streaks === false) return others
          const bar = Math.max(30, Math.floor(Number(settings.barWidth) || 110))
          return others + 4 + bar + (state.labelW ? state.labelW + 8 : 0)
        })
      }

      const timeX = (rc, t) => rc.timeScale.indexToX(rc.dataLayer.timeToIndexFloat(t))

      const scaleFor = (view) => {
        const key = `${state.updatedAt}|${view}`
        if (state.scaleFor !== key && state.body) {
          state.scale = heatScale(state.body, view)
          state.scaleFor = key
        }
        return state.scale
      }

      // Each strike as a pair of strips hugging its line: calls just above,
      // puts just below. Capped, so a chart zoomed in to a few strikes keeps
      // its candles readable instead of turning into blocks of colour.
      const STRIP_MAX_PX = 16
      const bands = (rc, body = state.body) => {
        if (!body) return []
        const gap = strikeGap(body.strikes)
        const out = []
        for (let i = 0; i < body.strikes.length; i++) {
          const strike = body.strikes[i]
          const y = rc.priceScale.priceToY(strike)
          if (y == null || Number.isNaN(y)) continue
          const gapPx = Math.abs(rc.priceScale.priceToY(strike + gap) - y)
          const strip = Math.max(1, Math.min(STRIP_MAX_PX, gapPx * 0.4))
          if (y + strip < 0 || y - strip > rc.plotHeight) continue
          out.push({ i, strike, y, strip, top: y - strip, bottom: y + strip })
        }
        return out
      }

      // Where a side is drawn in a band: calls above the line, puts below,
      // and a single view centred on it.
      const sideRect = (b, side, view) => {
        if (view !== 'both') return { top: b.y - b.strip / 2, h: b.strip }
        return side === 'ce' ? { top: b.y - b.strip, h: b.strip - 0.5 } : { top: b.y + 0.5, h: b.strip - 0.5 }
      }

      const streakLayout = (rc, settings) => {
        const body = state.body
        if (!body || settings.streaks === false) return null
        const width = Math.max(30, Math.floor(Number(settings.barWidth) || 110))
        const right = rc.plotWidth - 4 - state.edgeHeld
        const view = String(settings.view || 'both')
        let max = 1
        for (const row of body.ladder) {
          for (const side of ['ce', 'pe']) {
            const s = row[side]
            if (s?.observed && s.cls !== 'steady') max = Math.max(max, Math.abs(s.streak_oi_change || 0))
          }
        }
        const byStrike = new Map(body.ladder.map((r) => [r.strike, r]))
        const rows = []
        for (const b of bands(rc)) {
          const row = byStrike.get(b.strike)
          if (!row || !row.observed) continue
          rows.push({ ...b, row })
        }
        return { rows, right, left: right - width, width, max, view }
      }

      const heatPrimitive = {
        zOrder() {
          return 'bottom'
        },
        draw(c, rc) {
          const settings = ctx.settings()
          holdEdge(c)
          state.edgeHeld = rightEdgeHeld(c, rc, edgeOwner)
          keepLatestClear(rc, rightEdgeHeld(c, rc))
          if (!state.body || settings.heatmap === false) return
          const stripEnd = rc.plotWidth - state.edgeHeld
          const dpr = rc.dpr || 1
          const view = String(settings.view || 'both')
          const alpha = Math.min(1, Math.max(0.1, (Number(settings.opacity) || 35) / 100))
          const half = rc.timeScale.barSpacing / 2
          const sides = view === 'calls' ? ['ce'] : view === 'puts' ? ['pe'] : ['ce', 'pe']
          // Past sessions (Load Past Sessions on) then today, each over its own bars.
          const days = [...state.past.map((d) => d.body).filter(Boolean), state.body]
          c.save()
          for (const body of days) {
            // Each day is scaled against its own flow, so a quiet day still shows.
            const scale = body === state.body ? scaleFor(view) : pastScale(body, view)
            const times = body.times_epoch
            if (!Array.isArray(times) || !times.length) continue
            const stepS = Number(body.step_seconds) || 60
            const xs = times.map((t) => timeX(rc, t) - half)
            const xEnd = timeX(rc, times[times.length - 1] + stepS) - half
            if (!(xEnd > 0) || xs[0] > stripEnd) continue
            // Below this a move is noise against the day's flow and is left
            // out, so the strips show where something happened.
            const floor = scale * 0.08
            for (const b of bands(rc, body)) {
              for (const side of sides) {
                const row = body.heat?.[side]?.[b.i]
                if (!row) continue
                const { top, h } = sideRect(b, side, view)
                for (let j = 0; j < times.length; j++) {
                  const v = row[j]
                  if (!v || Math.abs(v) < floor) continue
                  const x0 = xs[j]
                  const x1 = j + 1 < times.length ? xs[j + 1] : xEnd
                  const x1c = Math.min(x1, stripEnd)
                  if (x1c < 0 || x0 > stripEnd || !(x1c > x0)) continue
                  c.globalAlpha = alpha * Math.min(1, 0.25 + (0.75 * Math.abs(v)) / scale)
                  c.fillStyle = v > 0 ? GREEN : RED
                  c.fillRect(x0 * dpr, top * dpr, Math.max(1, x1c - x0) * dpr, h * dpr)
                }
              }
            }
          }
          c.restore()
        },
      }

      const drawTooltip = (c, rc, lines) => {
        if (!hoverPoint) return
        const dpr = rc.dpr || 1
        const fontPx = 11
        const pad = 6
        c.font = `${fontPx * dpr}px sans-serif`
        const w = Math.max(...lines.map((l) => c.measureText(l).width / dpr))
        const h = lines.length * (fontPx + 4) + pad * 2
        const x = Math.max(4, hoverPoint.x - w - pad * 2 - 14)
        const y = Math.min(rc.plotHeight - h - 4, Math.max(4, hoverPoint.y - h / 2))
        c.globalAlpha = 1
        c.fillStyle = TOOLTIP_BG
        c.beginPath()
        c.roundRect(x * dpr, y * dpr, (w + pad * 2) * dpr, h * dpr, 4 * dpr)
        c.fill()
        c.fillStyle = TOOLTIP_FG
        c.textBaseline = 'top'
        lines.forEach((l, k) => c.fillText(l, (x + pad) * dpr, (y + pad + k * (fontPx + 4)) * dpr))
      }

      // Where each visible streak marker sits this frame.
      const visibleEvents = (rc, settings) => {
        const body = state.body
        if (!body || settings.events === false) return []
        const view = String(settings.view || 'both')
        const out = []
        body.events.forEach((e, index) => {
          if (view === 'calls' && e.side !== 'CE') return
          if (view === 'puts' && e.side !== 'PE') return
          const x = timeX(rc, e.epoch)
          const y = rc.priceScale.priceToY(e.strike)
          const end = rc.plotWidth - state.edgeHeld
          if (y == null || Number.isNaN(y) || x < 0 || x > end || y < 0 || y > rc.plotHeight) return
          out.push({ e, index, x, y, r: e.minutes >= 20 ? 6 : e.minutes >= 15 ? 4.5 : 3 })
        })
        return out
      }

      const eventAt = (rc, settings, x, y) => {
        let best = null
        for (const v of visibleEvents(rc, settings)) {
          const d = Math.hypot(x - v.x, y - v.y)
          if (d <= v.r + 3 && (!best || d < best.distance)) best = { index: v.index, distance: d }
        }
        return best
      }

      // The days drawn behind the candles, oldest first; today is the last.
      const heatDays = () => [...state.past.map((d) => d.body).filter(Boolean), state.body].filter(Boolean)

      // The heat-map block under (x, y), or null: which day, strike row and step.
      const heatAt = (rc, settings, x, y) => {
        if (settings.heatmap === false || !state.body) return null
        if (x > rc.plotWidth - state.edgeHeld) return null
        const view = String(settings.view || 'both')
        const half = rc.timeScale.barSpacing / 2
        const days = heatDays()
        for (let d = days.length - 1; d >= 0; d--) {
          const body = days[d]
          const times = body.times_epoch
          if (!Array.isArray(times) || !times.length) continue
          const stepS = Number(body.step_seconds) || 60
          if (x < timeX(rc, times[0]) - half || x >= timeX(rc, times[times.length - 1] + stepS) - half) continue
          let lo = 0
          let hi = times.length - 1
          while (lo < hi) {
            const mid = (lo + hi + 1) >> 1
            if (timeX(rc, times[mid]) - half <= x) lo = mid
            else hi = mid - 1
          }
          // The strike whose strips hold y; between strikes, nothing.
          const b = bands(rc, body).find((r) => y >= r.top && y <= r.bottom)
          if (!b) return null
          if (view === 'calls' && y > b.y) return null
          if (view === 'puts' && y < b.y) return null
          return { day: d, i: b.i, j: lo }
        }
        return null
      }

      const cellText = (label, body, side, i, j) => {
        const v = body.heat?.[side]?.[i]?.[j]
        const code = body.heat_cls?.[side]?.[i]?.[j]
        if (v == null && !code) return `${label}: not recorded this minute`
        const cls = CLASS_OF[code] ?? (v ? null : 'steady')
        const size = Math.abs(Number(v) || 0)
        if (cls === 'steady' || (!cls && !size)) return `${label}: no change`
        const moved = cls ? (OI_DOWN.has(cls) ? -size : size) : null
        const reading = cls ? READING[cls] : Number(v) > 0 ? 'helps the index' : 'weighs on the index'
        return `${label}: ${reading}${moved != null ? `, ${formatOi(moved, body.oi_unit)}` : `, ${formatOi(size, body.oi_unit).replace('+', '')} moved`}`
      }

      const heatTooltip = (id) => {
        const [d, i, j] = id.slice(HEAT_ID.length).split(':').map(Number)
        const body = heatDays()[d]
        if (!body) return null
        const times = body.times_epoch
        const stepS = Number(body.step_seconds) || 60
        const at = (t) => {
          const z = new Date((t + 19800) * 1000)
          return `${String(z.getUTCHours()).padStart(2, '0')}:${String(z.getUTCMinutes()).padStart(2, '0')}`
        }
        const span = stepS > 60 ? `${at(times[j])}-${at(times[j] + stepS)}` : at(times[j])
        const strike = body.strikes[i]
        const view = String(ctx.settings().view || 'both')
        const lines = [`${strike}  ${span}${body === state.body ? '' : `  (${body.date})`}`]
        if (view !== 'puts') lines.push(cellText('Calls', body, 'ce', i, j))
        if (view !== 'calls') lines.push(cellText('Puts', body, 'pe', i, j))
        return lines
      }

      const streakColor = (settings, side, s) =>
        settings.colours === 'direction' ? biasColor(s.bias) : actionColor(side, s.cls)

      const overlayPrimitive = {
        zOrder() {
          return 'top'
        },
        hitTest(x, y, rc) {
          const settings = ctx.settings()
          // A streak marker under the pointer names itself.
          const ev = eventAt(rc, settings, x, y)
          if (ev) {
            hoverPoint = { x, y }
            return { externalId: `${EVENT_ID}${ev.index}`, zOrder: 'top', distance: ev.distance }
          }
          const geom = streakLayout(rc, settings)
          if (geom && x >= geom.left && x <= geom.right) {
            const hit = geom.rows.find((r) => y >= r.top && y <= r.bottom)
            if (!hit) return null
            hoverPoint = { x, y }
            return { externalId: `${HOVER_ID}${hit.strike}`, zOrder: 'top', distance: Math.abs(y - hit.y) }
          }
          // A heat-map block names its strike, minute, reading and open interest moved.
          const cell = heatAt(rc, settings, x, y)
          if (!cell) return null
          hoverPoint = { x, y }
          return { externalId: `${HEAT_ID}${cell.day}:${cell.i}:${cell.j}`, zOrder: 'top', distance: 0 }
        },
        draw(c, rc) {
          const settings = ctx.settings()
          const dpr = rc.dpr || 1
          holdEdge(c)
          state.edgeHeld = rightEdgeHeld(c, rc, edgeOwner)
          const body = state.body
          c.save()
          c.textBaseline = 'middle'

          for (const { e, x, y, r } of visibleEvents(rc, settings)) {
            {
              c.fillStyle = streakColor(settings, e.side.toLowerCase() === 'ce' ? 'CE' : 'PE', { cls: e.kind, bias: e.bias })
              c.strokeStyle = rc.theme?.background || '#ffffff'
              c.lineWidth = dpr
              c.beginPath()
              c.moveTo(x * dpr, (y - r) * dpr)
              c.lineTo((x + r) * dpr, y * dpr)
              c.lineTo(x * dpr, (y + r) * dpr)
              c.lineTo((x - r) * dpr, y * dpr)
              c.closePath()
              c.fill()
              c.stroke()
            }
          }

          const geom = streakLayout(rc, settings)
          if (geom) {
            const minStreak = Math.max(1, Number(settings.minStreak) || 5)
            const sides = geom.view === 'calls' ? ['ce'] : geom.view === 'puts' ? ['pe'] : ['ce', 'pe']
            c.font = `${10 * dpr}px sans-serif`
            // Labels are placed after the bars, strongest first, and one that
            // would land on a label already placed is left out: strikes sit a
            // few pixels apart once zoomed out, and every label drawn at its
            // own row printed one over the next. The bar stays, and hovering
            // the strike still gives the reading in full.
            const labels = []
            for (const r of geom.rows) {
              sides.forEach((key) => {
                const s = r.row[key]
                if (!s || !s.observed) return
                const { top, h } = sideRect(r, key, geom.view)
                const mid = Math.min(rc.plotHeight - 6, Math.max(6, top + h / 2))
                if (s.cls === 'steady') {
                  c.globalAlpha = 0.6
                  c.fillStyle = NEUTRAL
                  c.fillRect((geom.right - 3) * dpr, (mid - 1) * dpr, 3 * dpr, 2 * dpr)
                  return
                }
                const len = Math.max(3, (geom.width * Math.abs(s.streak_oi_change || 0)) / geom.max)
                c.globalAlpha = 0.85
                c.fillStyle = streakColor(settings, key.toUpperCase(), s)
                c.fillRect((geom.right - len) * dpr, top * dpr, len * dpr, h * dpr)
                if (s.streak_minutes >= minStreak && h >= 5) {
                  const text = `${key === 'ce' ? 'Call' : 'Put'} ${SHORT[s.cls] ?? s.cls} ${Math.round(s.streak_minutes)}m`
                  labels.push({ text, mid, len, weight: Math.abs(s.streak_oi_change || 0) })
                }
              })
            }
            const LABEL_GAP_PX = 11
            const placed = []
            labels.sort((a, b) => b.weight - a.weight)
            c.globalAlpha = 1
            c.fillStyle = rc.theme?.axisText || TOOLTIP_FG
            let widest = 0
            for (const l of labels) {
              if (placed.some((y) => Math.abs(y - l.mid) < LABEL_GAP_PX)) continue
              placed.push(l.mid)
              const tw = c.measureText(l.text).width / dpr
              widest = Math.max(widest, tw + l.len - geom.width)
              c.fillText(l.text, (geom.right - l.len - tw - 4) * dpr, l.mid * dpr)
            }
            // How far labels reach left of the streak column, held next frame.
            state.labelW = Math.max(0, Math.ceil(widest))

            const hovered = rc.hoverId && String(rc.hoverId).startsWith(HOVER_ID)
              ? Number(String(rc.hoverId).slice(HOVER_ID.length))
              : null
            const row = hovered != null ? body.ladder.find((r) => r.strike === hovered) : null
            if (row) {
              drawTooltip(c, rc, [
                `${row.strike}${row.atm ? '  (ATM)' : ''}`,
                sideText('Calls', row.ce, body.oi_unit),
                sideText('Puts', row.pe, body.oi_unit),
              ])
            }
          }

          const evHover = rc.hoverId && String(rc.hoverId).startsWith(EVENT_ID)
            ? body?.events[Number(String(rc.hoverId).slice(EVENT_ID.length))]
            : null
          if (evHover) {
            drawTooltip(c, rc, [
              `${evHover.time}  ${evHover.strike} ${evHover.side === 'CE' ? 'call' : 'put'}`,
              `${evHover.side === 'CE' ? 'Call' : 'Put'} ${READING[evHover.kind] ?? evHover.kind} for ${evHover.minutes} minutes in a row`,
              `Open interest moved ${formatOi(evHover.oi_change, body.oi_unit)} over the streak`,
              'Marker size: small 10 min, medium 15 min, large 20 min',
            ])
          }

          const heatHover = rc.hoverId && String(rc.hoverId).startsWith(HEAT_ID) ? heatTooltip(String(rc.hoverId)) : null
          if (heatHover) drawTooltip(c, rc, heatHover)

          // The colour key, just above the status line.
          if (body && settings.legend !== false) {
            const items = settings.colours === 'direction'
              ? [[GREEN, 'Helps the index'], [RED, 'Weighs on the index'], [NEUTRAL, 'Side unclear']]
              : LEGEND.map(([k, label]) => [ACTION_COLORS[k], label])
            c.font = `${10 * dpr}px sans-serif`
            c.textBaseline = 'middle'
            let lx = 8
            const ly = rc.plotHeight - 30
            c.globalAlpha = 0.75
            c.fillStyle = TOOLTIP_BG
            const total = items.reduce((w, [, label]) => w + 16 + c.measureText(label).width / dpr + 10, 0)
            c.beginPath()
            c.roundRect(4 * dpr, (ly - 9) * dpr, (total + 8) * dpr, 18 * dpr, 4 * dpr)
            c.fill()
            c.globalAlpha = 1
            for (const [color, label] of items) {
              c.fillStyle = color
              c.fillRect(lx * dpr, (ly - 4) * dpr, 10 * dpr, 8 * dpr)
              c.fillStyle = TOOLTIP_FG
              c.fillText(label, (lx + 14) * dpr, ly * dpr)
              lx += 16 + c.measureText(label).width / dpr + 10
            }
          }

          // The one line of words: what is drawn, or why nothing is.
          const text = state.problem
            ? `Writer Flow: ${state.problem}`
            : body
              ? `Writer Flow ${body.underlying} ${body.expiry}${expiredNote(body)}, ${Math.round((body.step_seconds || 60) / 60)} min steps, OI in ${body.oi_unit === 'lots' ? 'lots' : 'lakh qty'}, ${body.times[body.times.length - 1] ?? ''}${pastNote(state.past)}`
              : 'Writer Flow: loading'
          c.font = `${11 * dpr}px sans-serif`
          c.globalAlpha = 0.8
          c.fillStyle = state.problem ? '#eab308' : rc.theme?.axisText || NEUTRAL
          c.textBaseline = 'bottom'
          c.fillText(text, 8 * dpr, (rc.plotHeight - 6) * dpr)
          c.restore()
        },
      }

      ctx.addPrimitive(heatPrimitive)
      ctx.addPrimitive(overlayPrimitive)

      const stop = startPolling(
        ctx,
        (body) => {
          state.body = body
          state.problem = null
          state.updatedAt = Date.now()
          ctx.requestRecompute()
        },
        (message) => {
          state.problem = message
          ctx.requestRecompute()
        },
        () => {
          state.body = null
          state.problem = null
          ctx.requestRecompute()
        },
      )
      const stopPast = watchPastDays(ctx, 5, (past) => {
        state.past = past
        ctx.requestRecompute()
      })

      return () => {
        stop()
        stopPast()
        if (edgeCanvas) releaseRightEdge(edgeCanvas, edgeOwner)
        ctx.removePrimitive(heatPrimitive)
        ctx.removePrimitive(overlayPrimitive)
      }
    },
  })

  registerIndicator({
    id: 'writer-flow-totals',
    name: 'Writer Flow Totals',
    category: 'Custom',
    placement: 'pane',
    noTimeframe: true,

    inputs: [underlyingInput, stepInput, readInput, historyInput, sessionsInput],

    plots: [
      // No dashed last-value line: the day's total is usually the pane's high,
      // so the line ran through the pane title (23-Nov-2026). The axis tag stays.
      { key: 'calls', type: 'line', title: 'Call OI added since open', style: { color: RED, lineWidth: 2, priceLineVisible: false } },
      { key: 'puts', type: 'line', title: 'Put OI added since open', style: { color: GREEN, lineWidth: 2, priceLineVisible: false } },
      {
        key: 'net',
        type: 'histogram',
        title: 'This bar: put OI minus call OI',
        // Its own hidden scale: a bar's change is a sliver of the running totals,
        // and on theirs it would not show at all. Only right, left, '' and
        // overlay:<name> are scales; any other name is dropped without a word.
        priceScaleId: 'overlay:writer-flow-net',
        style: { color: GREEN, base: 0 },
        colorBy: ({ value }) => (value >= 0 ? GREEN : RED),
      },
    ],

    // Bars before the record began, or after its last step, are gaps.
    calc(bars, settings, store) {
      const n = bars.length
      const calls = new Array(n).fill(null)
      const puts = new Array(n).fill(null)
      const net = new Array(n).fill(null)
      // Past sessions first, then today; each starts again from 0 at its own open.
      const days = [...(store?.writerFlowPast || []).map((d) => d.body?.totals), store?.writerFlowTotals]
      // Lakh quantity on NSE and BSE; lots, as MCX quotes them, on MCX.
      const scale = store?.writerFlowUnit === 'lots' ? 1 : 1e5
      for (const totals of days) {
        if (!Array.isArray(totals) || totals.length === 0) continue
        fillTotals(bars, totals, scale, calls, puts, net)
      }
      return { calls, puts, net }
    },

    attach(ctx) {
      // A "?" at the pane's top right; hovered, it says what the lines and
      // bars mean. The engine has no description field for a study, and the
      // pane was being read as "red is bad, green is good" without its limits.
      const help = {
        zOrder() {
          return 'top'
        },
        hitTest(x, y, rc) {
          const { cx, cy } = helpSpot(rc)
          if (Math.hypot(x - cx, y - cy) > HELP_RADIUS_PX + 3) return null
          return { externalId: TOTALS_HELP_ID, zOrder: 'top', distance: 0 }
        },
        draw(c, rc) {
          drawTotalsHelp(c, rc, rc.hoverId === TOTALS_HELP_ID, ctx.store?.writerFlowUnit)
        },
      }
      // A host without primitives still gets the totals.
      if (typeof ctx.addPrimitive === 'function') ctx.addPrimitive(help)
      const stop = startPolling(
        ctx,
        (body) => {
          ctx.store.writerFlowTotals = body.totals
          ctx.store.writerFlowUnit = body.oi_unit
          ctx.requestRecompute()
        },
        () => {
          ctx.store.writerFlowTotals = null
          ctx.requestRecompute()
        },
        () => {
          ctx.store.writerFlowTotals = null
          ctx.requestRecompute()
        },
      )
      const stopPast = watchPastDays(ctx, 10, (past) => {
        ctx.store.writerFlowPast = past
        ctx.requestRecompute()
      })
      return () => {
        stopPast()
        if (typeof stop === 'function') stop()
        if (typeof ctx.removePrimitive === 'function') ctx.removePrimitive(help)
      }
    },
  })

  registerIndicator(trendIndicator(underlyingInput, stepInput, readInput, historyInput, sessionsInput))
  registerIndicator(levelsIndicator(underlyingInput, nulls))
}


/** One session's writer lean onto the bars it covers. Returns the last bar filled, or -1. */
function fillTrend(bars, body, lean, push) {
  const n = bars.length
  const trend = body?.trend
  // The trend carries its own one-minute times; the heatmap's step may differ.
  const epochs = Array.isArray(trend?.epochs) ? trend.epochs : body?.times_epoch
  if (!trend || !Array.isArray(trend.cumulative) || !Array.isArray(epochs) || !epochs.length) return -1
  const scale = body.oi_unit === 'lots' ? 1 : 1e5
  const first = epochs[0]
  const last = epochs[epochs.length - 1]
  let k = 0
  let lastFilled = -1
  for (let i = 0; i < n; i++) {
    const start = bars[i].time
    const end = i + 1 < n ? bars[i + 1].time : Number.POSITIVE_INFINITY
    if (end <= first || start > last) {
      while (k < epochs.length && epochs[k] < start) k++
      continue
    }
    let sum = 0
    let any = false
    while (k < epochs.length && epochs[k] < end) {
      if (epochs[k] >= start) {
        sum += trend.pressure[k] || 0
        any = true
      }
      k++
    }
    const idx = Math.min(k, epochs.length) - 1
    if (idx < 0) continue
    lean[i] = trend.cumulative[idx] / scale
    push[i] = any ? sum / scale : 0
    lastFilled = i
  }
  return lastFilled
}

/** One session's running totals onto the bars it covers; other bars are left as they are. */
function fillTotals(bars, totals, scale, calls, puts, net) {
  const n = bars.length
  const first = totals[0].epoch
  const last = totals[totals.length - 1].epoch
  let k = 0
  let ceSum = 0
  let peSum = 0
  for (let i = 0; i < n; i++) {
    const start = bars[i].time
    const end = i + 1 < n ? bars[i + 1].time : Number.POSITIVE_INFINITY
    if (end <= first || start > last) {
      // Skip steps that fall before this bar, without counting them.
      while (k < totals.length && totals[k].epoch < start) {
        ceSum += totals[k].ce_change || 0
        peSum += totals[k].pe_change || 0
        k++
      }
      continue
    }
    let ce = 0
    let pe = 0
    while (k < totals.length && totals[k].epoch < end) {
      if (totals[k].epoch >= start) {
        ce += totals[k].ce_change || 0
        pe += totals[k].pe_change || 0
      }
      ceSum += totals[k].ce_change || 0
      peSum += totals[k].pe_change || 0
      k++
    }
    calls[i] = ceSum / scale
    puts[i] = peSum / scale
    net[i] = (pe - ce) / scale
  }
}

// ------------------------------------------------------------- writer trend

const TREND_KEYS = [
  'tOverall', 'tScore', 'tWriters', 'tPcrVote', 'tWallVote', 'tStrength', 'tRecent', 'tTurning',
  'tSince', 'tPcrOpen', 'tPcrNow', 'tSupOpen', 'tSupNow', 'tResOpen', 'tResNow', 'tPrice', 'tNet', 'tEarly', 'tMinutes',
]

function hhmmNumber(text) {
  const m = /^(\d{2}):(\d{2})$/.exec(String(text || ''))
  return m ? Number(m[1]) * 100 + Number(m[2]) : null
}

function hhmmText(n) {
  if (n == null) return ''
  const h = Math.floor(n / 100)
  const m = n % 100
  return `${String(h).padStart(2, '0')}:${String(m).padStart(2, '0')}`
}

function signedPct(v, digits = 0) {
  if (v == null || !Number.isFinite(v)) return '-'
  const n = v * 100
  return `${n > 0 ? '+' : ''}${n.toFixed(digits)}%`
}

function strikeText(k) {
  if (k == null) return '-'
  return Number.isInteger(k) ? String(k) : k.toFixed(1)
}

/**
 * Writer Trend: which way option writers lean, from the first minute.
 *
 * The line is the open interest moved near the money since the record began,
 * signed by what it means for the underlying: call writers covering and put
 * writers adding lift it, the reverse pulls it down. Rising is writers
 * backing the underlying, falling is writers leaning on it. The bars are each
 * candle's own push. The pane is shaded by the line's side of zero.
 *
 * The table gives the day's verdict from three readings that do not restate
 * the price: writers' lean, the put-call ratio near the money since the open,
 * and whether the put and call walls moved. Two of three agreeing
 * calls a direction; the price move is shown beside it to compare.
 */
function trendIndicator(underlyingInput, stepInput, readInput, historyInput, sessionsInput) {
  return {
    id: 'writer-flow-trend',
    name: 'Writer Trend',
    category: 'Custom',
    placement: 'pane',
    noTimeframe: true,

    inputs: [
      underlyingInput,
      stepInput,
      readInput,
      historyInput,
      sessionsInput,
      { key: 'table', type: 'boolean', label: 'Direction Table', default: true, group: 'Display' },
      { key: 'shade', type: 'boolean', label: 'Shade By Lean', default: true, group: 'Display' },
    ],

    plots: [
      {
        key: 'lean',
        type: 'line',
        title: 'Writer lean since open',
        style: { color: GREEN, lineWidth: 2 },
        colorBy: ({ value }) => (value >= 0 ? GREEN : RED),
      },
      {
        key: 'push',
        type: 'histogram',
        title: 'This bar',
        priceScaleId: 'overlay:writer-trend-push',
        style: { color: GREEN, base: 0 },
        colorBy: ({ value }) => (value >= 0 ? GREEN : RED),
      },
    ],

    levels: () => [{ price: 0, title: '', color: NEUTRAL, lineStyle: 'dotted', lineWidth: 1 }],

    calc(bars, settings, store) {
      const n = bars.length
      const lean = new Array(n).fill(null)
      const push = new Array(n).fill(null)
      const out = { lean, push }
      for (const k of TREND_KEYS) out[k] = new Array(n).fill(null)
      // Past sessions first, each drawn over its own bars from its own open;
      // the readings and the table are today's.
      for (const d of store?.writerFlowPast || []) {
        if (d.body) fillTrend(bars, d.body, lean, push)
      }
      const body = store?.writerTrend
      const trend = body?.trend
      if (!trend) return out
      const lastFilled = fillTrend(bars, body, lean, push)
      if (lastFilled >= 0) {
        const at = (key, v) => {
          out[key][lastFilled] = v == null ? null : Number(v)
        }
        at('tOverall', trend.overall)
        at('tScore', trend.score)
        at('tWriters', trend.votes?.writers)
        at('tPcrVote', trend.votes?.pcr)
        at('tWallVote', trend.votes?.walls)
        at('tStrength', trend.strength)
        at('tRecent', trend.recent)
        at('tTurning', trend.turning ? 1 : 0)
        at('tSince', hhmmNumber(trend.since))
        at('tPcrOpen', trend.pcr_open)
        at('tPcrNow', trend.pcr_now)
        at('tSupOpen', trend.support_open)
        at('tSupNow', trend.support_now)
        at('tResOpen', trend.resistance_open)
        at('tResNow', trend.resistance_now)
        at('tPrice', trend.price_change)
        at('tNet', body.read === 'raw' ? 0 : body.read === 'trades' ? 2 : 1)
        at('tEarly', trend.early ? 1 : 0)
        at('tMinutes', trend.minutes)
      }
      return out
    },

    background({ values, settings }) {
      if (settings.shade === false) return values.lean.map(() => null)
      return values.lean.map((v) => (v == null ? null : v > 0 ? 'rgba(34,197,94,0.06)' : v < 0 ? 'rgba(239,68,68,0.06)' : null))
    },

    table({ values, settings }) {
      if (settings.table === false) return null
      const n = values.lean.length
      let i = n - 1
      while (i >= 0 && values.tOverall[i] == null) i--
      if (i < 0) return null
      const v = (key) => values[key][i]
      const overall = v('tOverall')
      const turning = v('tTurning') === 1
      const word = overall > 0 ? 'BULLISH' : overall < 0 ? 'BEARISH' : 'SIDEWAYS'
      const colour = overall > 0 ? GREEN : overall < 0 ? RED : NEUTRAL
      const since = hhmmText(v('tSince'))
      const early = v('tEarly') === 1
      // "since" and "fading" are the writers' lean, so they are named only when
      // the writers vote the verdict's way: a bullish day carried by the ratio
      // and the walls printed the start of a bearish writer lean as its own.
      const writersAgree = overall !== 0 && v('tWriters') === overall
      const head = early
        ? `${word}, early (${Math.round(v('tMinutes') || 0)} min)`
        : `${word}${writersAgree && turning ? ', fading' : ''}${writersAgree && since ? ` since ${since}` : ''}`
      const vote = (x) => (x > 0 ? 'up' : x < 0 ? 'down' : 'flat')
      const voteColour = (x) => (x > 0 ? GREEN : x < 0 ? RED : NEUTRAL)
      const pcrOpen = v('tPcrOpen')
      const pcrNow = v('tPcrNow')
      const wall = (open, now) =>
        `${strikeText(now)}${open != null && open !== now ? ` from ${strikeText(open)}` : ''}`
      // Four rows, so the table fits a pane of its default height; the
      // verdict and the price share the first, which is what is read first.
      const rows = [
        [
          {
            text: head,
            bold: true,
            bgColor: colour,
            tooltip: `${v('tScore')} of 3 readings agree: writers ${vote(v('tWriters'))}, put-call ratio ${vote(v('tPcrVote'))}, walls ${vote(v('tWallVote'))}`,
          },
          { text: `Price ${signedPct(v('tPrice'), 2)}`, tooltip: 'The underlying since the record began, to compare with what writers did.' },
        ],
        [
          { text: 'Writers', textColor: voteColour(v('tWriters')) },
          {
            text: `${signedPct(v('tStrength'))}, 15m ${signedPct(v('tRecent'))}`,
            textColor: voteColour(v('tWriters')),
            tooltip: 'Share of the open interest moved near the money that backs the underlying (positive) or weighs on it (negative), since the open and over the last 15 minutes.',
          },
        ],
        [
          { text: 'PCR', textColor: voteColour(v('tPcrVote')) },
          {
            text: pcrOpen != null && pcrNow != null ? `${pcrOpen.toFixed(2)} -> ${pcrNow.toFixed(2)}` : '-',
            textColor: voteColour(v('tPcrVote')),
            tooltip: 'Put open interest over call open interest near the money, at the open and now, both read around the current price so a price move alone does not change it. Rising means puts are being written faster: support for the underlying.',
          },
        ],
        [
          { text: 'Walls (rec.)', textColor: voteColour(v('tWallVote')) },
          {
            text: `${wall(v('tSupOpen'), v('tSupNow'))} / ${wall(v('tResOpen'), v('tResNow'))}`,
            textColor: voteColour(v('tWallVote')),
            tooltip: 'Put wall: the strike at or below the price holding the most put open interest. Call wall: the strike at or above it holding the most call open interest. "from" is where each stood at the open. Read over the strikes Writer Flow records (OI_FLOW_STRIKES_AROUND_ATM either side), so the OI Profile, which reads a wider window, can name a farther wall.',
          },
        ],
      ]
      if (v('tNet') === 0) rows[0][1].text += ' (raw premium)'
      else if (v('tNet') === 2) rows[0][1].text += ' (trades)'
      // A solid backing, as the tooltips have: the lean line and its bars run
      // under the table, and through it the text could not be read.
      for (const row of rows) {
        for (const cell of row) {
          if (!cell.bgColor) cell.bgColor = TOOLTIP_BG
          if (!cell.textColor) cell.textColor = TOOLTIP_FG
        }
      }
      return { rows, options: { position: 'top-right', cellWidth: 'auto', fontSize: 10, background: TOOLTIP_BG } }
    },

    attach(ctx) {
      const stop = startPolling(
        ctx,
        (body) => {
          ctx.store.writerTrend = body
          ctx.requestRecompute()
        },
        () => {
          ctx.store.writerTrend = null
          ctx.requestRecompute()
        },
        () => {
          ctx.store.writerTrend = null
          ctx.requestRecompute()
        },
      )
      const stopPast = watchPastDays(ctx, 10, (past) => {
        ctx.store.writerFlowPast = past
        ctx.requestRecompute()
      })
      return () => {
        stopPast()
        if (typeof stop === 'function') stop()
      }
    },
  }
}

// ------------------------------------------------------------- option levels

const LEVELS_CELL = 'option-levels-strike:'
const MAX_LEVELS = 4 // the most lines drawn on each side, strongest first
const LEVEL_SHARE = 0.33 // a second level shows only if it holds this share of the strongest
const LINE_MIN = 1 // px, the weakest level drawn
const LINE_MAX = 6 // px, the strongest wall of the recorded cycle

/**
 * Whether a strike is drawn as support (true) or resistance (false). Puts
 * count only at or below the price and calls only at or above it, the rule
 * the server's levels use: chosen by the bigger side alone, in-the-money calls
 * drew BANKNIFTY 64,500 as resistance under a price of 64,635 (20-Nov-2026).
 * Within half a strike of the price either side may hold it.
 */
/**
 * " (expired)" once the series an answer reads has stopped trading, else "".
 * From the close of an expiry to the next open, the last session shown is the
 * expired series', whose walls no longer hold anything. Pure.
 */
export function expiredNote(body, now = Date.now()) {
  const close = Number(body?.expiry_close)
  return Number.isFinite(close) && close > 0 && now / 1000 >= close ? ' (expired)' : ''
}

export function levelSide(wall, spot, half) {
  if (!Number.isFinite(spot)) return wall.put >= wall.call
  const below = wall.strike <= spot + half
  const above = wall.strike >= spot - half
  if (below && !above) return true
  if (above && !below) return false
  return wall.put >= wall.call
}

/** A level's line thickness from its month strength, across the full range so
 * the dominant wall is unmistakable; the primary on each side gets a touch more. */
function lineWeight(cell) {
  return Math.min(
    LINE_MAX,
    LINE_MIN + (LINE_MAX - LINE_MIN) * (cell.strength || 0) + (cell.primary ? 0.5 : 0)
  )
}

/**
 * Label centres, top to bottom, pushed down so no two sit closer than `gap`.
 * Each is compared with where the one above it ended up, not where it started:
 * three levels within a few pixels otherwise printed the third over the second.
 */
export function spreadLabels(ys, gap) {
  const out = []
  for (const y of ys) out.push(out.length && y - out[out.length - 1] < gap ? out[out.length - 1] + gap : y)
  return out
}

function formatStrike(k) {
  return Number(k).toLocaleString('en-IN', { maximumFractionDigits: 1 })
}

/** Open interest held, without a sign: lakh quantity on NSE and BSE, lots on MCX. */
function formatSize(value, unit) {
  const n = Math.abs(Number(value) || 0)
  if (unit === 'lots') return `${Math.round(n).toLocaleString('en-IN')} lots`
  return formatLakh(n).replace(/^\+/, '') // a held amount, not a change: no sign
}

/**
 * Option levels: the few levels where option writers actually sit, from
 * /writerflow/api/levels, drawn as clean lines rather than a wall of colour:
 *
 * - A thin line at each heavy wall: green where put writers hold the open
 *   interest (the put wall), red where call writers hold it (the call wall),
 *   named for what they are: measured, price held at them no more often than
 *   at any other price. Only the
 *   strongest on each side and any other holding a real share of it are drawn,
 *   so a trader sees the level that matters, not every strike.
 * - Thicker and brighter the more it has held over the recorded month (recent
 *   days count more), so the primary level on each side is the one positions
 *   built through the cycle; its label is filled, the rest outlined.
 * - Solid while the wall holds, dashed while writers are leaving it, with a
 *   bright tick where they are adding: the level ranking is the month, the solid
 *   or dashed state is today, minute by minute, as the open interest changes.
 * - A faint dashed line at the gamma flip: where price tends to stick, not a wall.
 *
 * It describes where writers sit; it does not forecast. Hover a level for its
 * put and call open interest and how each is changing, in words.
 */
function levelsIndicator(underlyingInput, nulls) {
  return {
    id: 'writer-flow-levels',
    name: 'Option Levels',
    category: 'Custom',
    placement: 'onchart',
    noTimeframe: true,

    inputs: [
      underlyingInput,
      { key: 'grow', type: 'boolean', label: 'Highlight Writers Adding', default: true, group: 'Display',
        tooltip: 'A strike where writers are adding over the last 10 minutes is shaded darker; one they are leaving is faded.' },
      { key: 'labels', type: 'boolean', label: 'Strike Labels', default: true, group: 'Display' },
      { key: 'gamma', type: 'boolean', label: 'Gamma Flip', default: true, group: 'Display',
        tooltip: "Where the options' net gamma changes sign. Price tends to stick and chop near it; it is not a wall." },
      { key: 'opacity', type: 'number', label: 'Strength (%)', default: 70, min: 20, max: 100, step: 5, group: 'Display' },
    ],

    plots: [{ key: 'lv', type: 'line', title: 'Option Levels', style: { visible: false } }],

    calc(bars) {
      return { lv: nulls(new Array(bars.length).fill(NaN)) }
    },

    attach(ctx) {
      // cells: where each strike band was drawn last frame, for hover and labels.
      const state = { body: null, problem: null, edgeHeld: 0, cells: [] }
      let hoverPoint = null

      const timeX = (rc, t) => rc.timeScale.indexToX(rc.dataLayer.timeToIndexFloat(t))
      // Put writers hold support, so green; call writers hold resistance, so red.
      const colorOf = (rc, role) =>
        (role === 'support' ? rc.theme?.upColor : rc.theme?.downColor) || rc.theme?.axisText
      const yOf = (rc, price) => {
        const y = rc.priceScale.priceToY(price)
        return y == null || Number.isNaN(y) ? null : y
      }

      // One cell per strike: its colour, how strong it is against the biggest
      // wall on the chart, and whether writers are adding or leaving.
      const strikeCells = (rc) => {
        const body = state.body
        const walls = body?.walls
        if (!walls || !walls.length) return []
        const peak = Math.max(1, ...walls.map((w) => Math.max(w.put, w.call)))
        const half = (Number(body.step) || 0) / 2
        const out = []
        for (const w of walls) {
          // Side is today's positioning (put writers below the price defend it,
          // call writers above cap it), so a level never shows green above the
          // price. Strength is the month: how strongly that side has held this
          // strike over the cycle, so the primary level is the one positions
          // built through, not just today's. Without a month yet, fall back to today.
          const support = levelSide(w, Number(body.spot), half)
          const role = support ? 'support' : 'resistance'
          const pPut = w.persist_put ?? w.put / peak
          const pCall = w.persist_call ?? w.call / peak
          const oi = support ? w.put : w.call
          const change = support ? w.put_change : w.call_change
          const top = yOf(rc, w.strike + half)
          const bottom = yOf(rc, w.strike - half)
          if (top == null || bottom == null) continue
          out.push({
            strike: w.strike,
            role,
            oi,
            put: w.put,
            call: w.call,
            put_change: w.put_change,
            call_change: w.call_change,
            change,
            strength: Math.max(0, Math.min(1, support ? pPut : pCall)),
            adding: change > peak * 0.02,
            leaving: change < -peak * 0.02,
            top: Math.min(top, bottom),
            bottom: Math.max(top, bottom),
          })
        }
        return out
      }

      // The levels worth drawing: the heaviest walls, not every strike. Each
      // side keeps its strongest (the primary level a trader watches) and any
      // other that holds a real share of it, so the chart reads as a few clear
      // lines rather than a wall of colour.
      const significant = (cells) => {
        const out = []
        for (const role of ['support', 'resistance']) {
          const side = cells.filter((cell) => cell.role === role).sort((a, b) => b.strength - a.strength)
          side.slice(0, MAX_LEVELS).forEach((cell, i) => {
            if (i === 0 || cell.strength >= LEVEL_SHARE) out.push({ ...cell, primary: i === 0 })
          })
        }
        return out
      }

      const behind = {
        zOrder() {
          return 'bottom'
        },
        draw(c, rc) {
          const settings = ctx.settings()
          state.edgeHeld = rightEdgeHeld(c, rc)
          const body = state.body
          if (!body) return
          const dpr = rc.dpr || 1
          const width = rc.plotWidth
          c.save()

          // A line at each heavy wall: green support, red resistance. Its
          // thickness and brightness track the month strength across a wide
          // range, so the dominant level stands out at a glance: a thread at the
          // weak end, a bold band near LINE_MAX at the strongest. Solid while it
          // holds, dashed while writers leave it.
          const cap = Math.max(0.3, Math.min(1, (Number(settings.opacity) || 70) / 100))
          const end = width - state.edgeHeld
          state.cells = significant(strikeCells(rc))
          for (const cell of state.cells) {
            const y = (cell.top + cell.bottom) / 2
            if (y < 0 || y > rc.plotHeight) continue
            c.strokeStyle = colorOf(rc, cell.role)
            c.lineWidth = lineWeight(cell) * dpr
            c.globalAlpha = Math.min(0.96, cap * (0.4 + 0.6 * cell.strength) * (cell.adding ? 1.12 : 1))
            c.setLineDash(settings.grow !== false && cell.leaving ? [7 * dpr, 4 * dpr] : [])
            c.beginPath()
            c.moveTo(0, y * dpr)
            c.lineTo(end * dpr, y * dpr)
            c.stroke()
            // Writers adding here: a solid tick at the right edge, full strength.
            if (settings.grow !== false && cell.adding) {
              c.setLineDash([])
              c.globalAlpha = Math.min(0.95, 0.6 + 0.4 * cell.strength)
              c.lineWidth = Math.max(3 * dpr, c.lineWidth)
              c.beginPath()
              c.moveTo((end - 14) * dpr, y * dpr)
              c.lineTo(end * dpr, y * dpr)
              c.stroke()
            }
          }
          c.setLineDash([])

          // The gamma flip through the day, read every few minutes.
          const flips = body.gamma?.flips || []
          if (settings.gamma !== false && flips.length) {
            const end = width - state.edgeHeld
            const gxs = body.gamma.epochs.map((t) => timeX(rc, t))
            c.strokeStyle = rc.theme?.lineColor || rc.theme?.axisText
            c.lineWidth = dpr
            c.globalAlpha = 0.55
            c.setLineDash([2 * dpr, 4 * dpr])
            c.beginPath()
            let open = false
            for (let j = 0; j < flips.length; j++) {
              const y = flips[j] == null ? null : yOf(rc, flips[j])
              const x0 = Math.max(0, gxs[j])
              const x1 = Math.min(end, j + 1 < flips.length ? gxs[j + 1] : end)
              if (y == null || !(x1 > x0)) {
                open = false
                continue
              }
              if (!open) c.moveTo(x0 * dpr, y * dpr)
              else c.lineTo(x0 * dpr, y * dpr)
              c.lineTo(x1 * dpr, y * dpr)
              open = true
            }
            c.stroke()
            c.setLineDash([])
          }
          c.restore()
        },
      }

      const drawTooltip = (c, rc, lines) => {
        if (!hoverPoint) return
        const dpr = rc.dpr || 1
        const fontPx = 11
        const pad = 6
        c.font = `${fontPx * dpr}px sans-serif`
        const w = Math.max(...lines.map((l) => c.measureText(l).width / dpr))
        const h = lines.length * (fontPx + 4) + pad * 2
        const x = Math.max(4, hoverPoint.x - w - pad * 2 - 14)
        const y = Math.min(rc.plotHeight - h - 4, Math.max(4, hoverPoint.y - h / 2))
        c.globalAlpha = 0.96
        c.fillStyle = rc.theme?.background || TOOLTIP_BG
        c.strokeStyle = rc.theme?.grid || rc.theme?.axisLine || TOOLTIP_FG
        c.lineWidth = dpr
        c.beginPath()
        c.roundRect(x * dpr, y * dpr, (w + pad * 2) * dpr, h * dpr, 4 * dpr)
        c.fill()
        c.stroke()
        c.globalAlpha = 1
        c.fillStyle = rc.theme?.axisText || TOOLTIP_FG
        c.textBaseline = 'top'
        lines.forEach((l, k) => c.fillText(l, (x + pad) * dpr, (y + pad + k * (fontPx + 4)) * dpr))
      }

      const cellLines = (body, cell) => {
        const unit = body.oi_unit
        const strong = cell.role === 'support' ? 'Put writers' : 'Call writers'
        const moving = cell.adding
          ? `${cell.role === 'support' ? 'Puts' : 'Calls'} adding here (${formatOi(cell.change, unit)} in 10 min)`
          : cell.leaving
            ? `${cell.role === 'support' ? 'Puts' : 'Calls'} leaving here (${formatOi(cell.change, unit)} in 10 min)`
            : 'Holding, little change in 10 min'
        return [
          `${formatStrike(cell.strike)}  ${cell.role === 'support' ? 'put wall' : 'call wall'}`,
          `${strong} ${formatSize(cell.oi, unit)} hold this strike`,
          `Puts ${formatSize(cell.put, unit)}, calls ${formatSize(cell.call, unit)}`,
          moving,
          'Green: put writers hold it. Red: call writers hold it.',
          'Thickness is a month of positioning; dashed means writers leaving now.',
          // Measured over 36 sessions to 9-Dec-2026: the walls at the open sat
          // about 2% away and were rarely reached; when reached, price held at
          // them no more often than at any other price (BANKNIFTY 13 of 28
          // touches against 49% for any level).
          'Price held at these walls no more often than at other prices. Not a forecast.',
        ]
      }

      const front = {
        zOrder() {
          return 'top'
        },
        hitTest(x, y, rc) {
          // Only the right margin answers, so the crosshair and price readout
          // keep the rest of the chart. Hover a strike there for its writers.
          if (x < rc.plotWidth - state.edgeHeld - 170) return null
          for (const cell of state.cells) {
            if (y >= cell.top - 1 && y <= cell.bottom + 1) {
              hoverPoint = { x, y }
              return { externalId: `${LEVELS_CELL}${cell.strike}`, zOrder: 'top', distance: 0 }
            }
          }
          return null
        },
        draw(c, rc) {
          const settings = ctx.settings()
          const dpr = rc.dpr || 1
          state.edgeHeld = rightEdgeHeld(c, rc)
          const body = state.body
          c.save()

          let tagsWidth = 0
          // A label at the right edge on each drawn level, in its colour, the
          // primary one on each side filled and the rest outlined, so the level
          // a trader watches is named and ranked at a glance.
          if (body && settings.labels !== false && state.cells.length) {
            const named = [...state.cells].sort((a, b) => (a.top + a.bottom) / 2 - (b.top + b.bottom) / 2)
            const ys = spreadLabels(named.map((cell) => (cell.top + cell.bottom) / 2), 15)
            named.forEach((cell, i) => {
              cell._y = ys[i]
            })
            c.font = `${10 * dpr}px sans-serif`
            c.textBaseline = 'middle'
            const right = rc.plotWidth - 6 - state.edgeHeld
            for (const cell of named) {
              tagsWidth = Math.max(tagsWidth, c.measureText(formatStrike(cell.strike)).width / dpr + 10)
              const color = colorOf(rc, cell.role)
              const y = Math.max(8, Math.min(rc.plotHeight - 8, cell._y ?? (cell.top + cell.bottom) / 2))
              const text = formatStrike(cell.strike)
              const w = c.measureText(text).width / dpr + 10
              const x = right - w
              c.beginPath()
              c.roundRect(x * dpr, (y - 8) * dpr, w * dpr, 16 * dpr, 3 * dpr)
              if (cell.primary) {
                c.globalAlpha = 0.96
                c.fillStyle = color
                c.fill()
                c.globalAlpha = 1
                c.fillStyle = rc.theme?.background || '#ffffff'
              } else {
                c.globalAlpha = 0.85
                c.fillStyle = rc.theme?.background || '#131722'
                c.fill()
                c.strokeStyle = color
                c.lineWidth = dpr
                c.setLineDash([])
                c.stroke()
                c.fillStyle = color
              }
              c.fillText(text, (x + 5) * dpr, y * dpr)
            }
          }

          // Words stay left of the strike tags: on the 8-Dec-2026 NIFTY chart
          // the status line ran under the 25,900 tag and was cut off.
          const wordsRight = rc.plotWidth - 6 - state.edgeHeld - (tagsWidth ? tagsWidth + 4 : 0)

          // The gamma flip's price, small, beside its line, on the chart's
          // background: it sits over the latest candles, which hid it.
          const flip = body?.gamma?.flip
          if (body && flip != null && settings.gamma !== false) {
            const y = yOf(rc, flip)
            if (y != null && y > 8 && y < rc.plotHeight - 8) {
              const text = `Gamma flip ${formatStrike(Math.round(flip))}`
              c.font = `${10 * dpr}px sans-serif`
              c.textBaseline = 'middle'
              const tw = c.measureText(text).width / dpr
              const x = wordsRight - tw
              c.globalAlpha = 0.75
              c.fillStyle = rc.theme?.background || '#131722'
              c.fillRect((x - 3) * dpr, (y - 16) * dpr, (tw + 6) * dpr, 14 * dpr)
              c.globalAlpha = 0.85
              c.fillStyle = rc.theme?.lineColor || rc.theme?.axisText
              c.fillText(text, x * dpr, (y - 9) * dpr)
            }
          }

          // Hover: one strike's writers, in words.
          const hover = rc.hoverId ? String(rc.hoverId) : ''
          if (body && hover.startsWith(LEVELS_CELL)) {
            const strike = Number(hover.slice(LEVELS_CELL.length))
            const cell = state.cells.find((cc) => cc.strike === strike)
            if (cell) drawTooltip(c, rc, cellLines(body, cell))
          }

          // The one line of words, bottom right: what is drawn, or why nothing is.
          const text = state.problem
            ? `Option levels: ${state.problem}`
            : body
              ? `Option levels ${body.underlying} ${body.expiry}${expiredNote(body)}, ${body.minute}`
              : 'Option levels: loading'
          c.font = `${11 * dpr}px sans-serif`
          c.textBaseline = 'bottom'
          c.globalAlpha = 0.8
          c.fillStyle = rc.theme?.axisText || NEUTRAL
          const tw = c.measureText(text).width / dpr
          c.fillText(text, (wordsRight - 2 - tw) * dpr, (rc.plotHeight - 6) * dpr)
          c.restore()
          state.labelCanvas = c
          holdRightLabels(c, labelsOwner, { width: tagsWidth ? tagsWidth + 6 : 0, note: true })
        },
      }
      const labelsOwner = {}
      ctx.addPrimitive(behind)
      ctx.addPrimitive(front)

      const stop = startPolling(
        ctx,
        (body) => {
          state.body = body
          state.problem = null
          ctx.requestRecompute()
        },
        (message) => {
          state.problem = message
          ctx.requestRecompute()
        },
        () => {
          state.body = null
          state.cells = []
          state.problem = null
          ctx.requestRecompute()
        },
        fetchLevels,
      )

      return () => {
        stop()
        ctx.removePrimitive(behind)
        ctx.removePrimitive(front)
        if (state.labelCanvas) releaseRightLabels(state.labelCanvas, labelsOwner)
      }
    },
  }
}
