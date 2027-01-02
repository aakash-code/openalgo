/**
 * Vega Analysis (strike window).
 *
 * The /vegaanalysis tool as a chart study: the Call Vega and Put Vega of a
 * window of strikes around ATM under any NIFTY, BANKNIFTY or SENSEX chart.
 * Every number comes from OpenAlgo's own endpoint (/vegaanalysis/api/data),
 * one request per session in the lookback; this module only places the values
 * on the chart's candles. With VEGA_SOURCE=stockmojo_first on the server the
 * StockMojo reading is StockMojo's own data and nothing else, in StockMojo's
 * colours: when StockMojo cannot answer, the table says why and no other
 * calculation is drawn in its place. The table's Data row names the source.
 *
 * Earlier days come from the days OpenAlgo keeps (/vegaanalysis/api/history),
 * many in one request, and more of them as the chart is scrolled back. They
 * are kept for the total vega change on the nearest expiry only.
 *
 * Readings:
 * - StockMojo: StockMojo's own call and put vega change since the open, with
 *   the Put-Call Difference. The default.
 * - Vega impact: the premium move caused by implied volatility alone since the open.
 * - Vega level: the window's total vega, shaded from its opening value.
 */

// ------------------------------------------------------------------ hover
// Hovering a line names its values at that minute. The chart owns hover: it
// asks hitTest() as the pointer moves and reports the pick on rc.hoverId, so
// there is nothing to clean up when the pointer leaves. Only within a few px
// of a line answers, so the crosshair keeps the rest of the pane.
const HOVER_ID = 'vega-window-bar:'
const HOVER_PX = 8

function barAt(rc, times, x) {
  const xOf = (i) => rc.timeScale.indexToX(rc.dataLayer.timeToIndexFloat(times[i]))
  let lo = 0
  let hi = times.length - 1
  if (hi < 0) return -1
  while (lo < hi) {
    const mid = (lo + hi) >> 1
    if (xOf(mid) < x) lo = mid + 1
    else hi = mid
  }
  const i = lo > 0 && Math.abs(xOf(lo - 1) - x) < Math.abs(xOf(lo) - x) ? lo - 1 : lo
  return Math.abs(xOf(i) - x) <= Math.max(6, rc.timeScale.barSpacing) ? i : -1
}

function hhmm(t) {
  const d = new Date((t + 19800) * 1000)
  return `${String(d.getUTCDate()).padStart(2, '0')} ${d.toLocaleString('en-IN', { month: 'short', timeZone: 'UTC' })} ${String(d.getUTCHours()).padStart(2, '0')}:${String(d.getUTCMinutes()).padStart(2, '0')}`
}

function drawTip(c, rc, x, y, lines) {
  const dpr = rc.dpr || 1
  // A short pane gets a tighter box, so the whole tooltip stays inside it.
  const tight = lines.length * 15 + 8 > rc.plotHeight - 8
  const fontPx = tight ? 9 : 11
  const lineGap = tight ? 1 : 4
  const pad = tight ? 3 : 6
  c.save()
  c.font = `${fontPx * dpr}px sans-serif`
  const w = Math.max(...lines.map((l) => c.measureText(l.text).width / dpr)) + pad * 2
  const h = lines.length * (fontPx + lineGap) + pad * 2 - lineGap
  // Beside the pointer, flipped to the left near the right edge, kept inside the pane.
  let left = x + 14
  if (left + w > rc.plotWidth - 4) left = x - 14 - w
  left = Math.max(4, left)
  const top = Math.max(4, Math.min(rc.plotHeight - h - 4, y - h / 2))
  c.globalAlpha = 0.96
  c.fillStyle = rc.theme?.background || '#131722'
  c.strokeStyle = rc.theme?.grid || '#2a2e39'
  c.lineWidth = dpr
  c.beginPath()
  c.roundRect(left * dpr, top * dpr, w * dpr, h * dpr, 4 * dpr)
  c.fill()
  c.stroke()
  c.globalAlpha = 1
  c.textBaseline = 'top'
  lines.forEach((l, k) => {
    c.fillStyle = l.color || rc.theme?.axisText || '#d1d4dc'
    c.fillText(l.text, (left + pad) * dpr, (top + pad + k * (fontPx + lineGap)) * dpr)
  })
  c.restore()
}

export default function ({ registerIndicator, withAlpha, onServerEvent }) {
  // StockMojo's own line colours, so the two charts read alike.
  const CE_COLOR = '#4caf50'
  const PE_COLOR = '#f5695f'
  const DIFF_COLOR = '#8b5cf6'
  const BASE_COLOR = '#6b7280'
  const HIDDEN = 'rgba(0,0,0,0)'
  const IST = 19800
  const TIMEFRAMES = new Set(['1m', '3m', '5m', '15m'])
  // StockMojo's own page refreshes its live lines every 30 seconds.
  const LIVE_REFRESH_S = 30
  // Why a session could not be drawn, by number: a table reads only value
  // columns, so the latest session's reason travels as its number. A handful
  // of fixed sentences, kept to a bound all the same.
  const REASONS = new Map()
  let lastReason = 0
  const reasonId = (text) => {
    for (const [id, known] of REASONS) if (known === text) return id
    if (REASONS.size >= 50) REASONS.delete(REASONS.keys().next().value)
    REASONS.set(++lastReason, text)
    return lastReason
  }

  const istParts = (t) => {
    const d = new Date((t + IST) * 1000)
    return { y: d.getUTCFullYear(), m: d.getUTCMonth(), d: d.getUTCDate(), wd: d.getUTCDay(), hm: d.getUTCHours() * 100 + d.getUTCMinutes() }
  }
  const isoDay = (t) => isoOfDay(dayOf(t))
  // Option session hours on a weekday (to 15:45, and one read after it); outside them a live session is not re-polled.
  function marketOpen(nowSec) {
    const p = istParts(nowSec)
    return p.wd >= 1 && p.wd <= 5 && p.hm >= 915 && p.hm <= 1546
  }

  const DAY_S = 86400
  const dayOf = (t) => Math.floor((t + IST) / DAY_S)
  const dayFromIso = (iso) => Math.round(Date.parse(`${iso}T00:00:00Z`) / 1000 / DAY_S)
  const isoOfDay = (day) => new Date(day * DAY_S * 1000).toISOString().slice(0, 10)
  // One history request covers at most a year, and at least three months, so
  // scrolling back does not ask again for every few candles.
  const MOST_DAYS = 365
  const LEAST_DAYS = 90
  const NEAR_SESSIONS = 10

  // Seconds in a chart interval: 5m, 1h, D, W, M ... Months and longer are only
  // told apart from a day by being longer.
  function intervalSeconds(code) {
    const m = /^(\d*)\s*([smhHdDwWMQY])/.exec(String(code || '1m'))
    if (!m) return 60
    const unit = { s: 1, m: 60, h: 3600, H: 3600, d: DAY_S, D: DAY_S, w: 7 * DAY_S, W: 7 * DAY_S, M: 31 * DAY_S, Q: 92 * DAY_S, Y: 366 * DAY_S }[m[2]]
    return (Number(m[1]) || 1) * unit
  }

  const dayName = (day) => new Date(day * DAY_S * 1000).toLocaleDateString('en-IN', { day: 'numeric', month: 'short', year: 'numeric', timeZone: 'UTC' })

  const BSE_ROOTS = new Set(['SENSEX', 'BANKEX', 'SENSEX50'])
  // The underlying a chart symbol belongs to: NIFTY, NIFTY29DEC26FUT and
  // NIFTY01DEC2625600CE all give NIFTY.
  function rootOf(symbol) {
    const sym = String(symbol || '').trim().toUpperCase()
    const m = /^([A-Z0-9&-]+?)\d{2}(?:JAN|FEB|MAR|APR|MAY|JUN|JUL|AUG|SEP|OCT|NOV|DEC)\d{2}/.exec(sym)
    return m ? m[1] : sym
  }

  function cfg(s, chartSymbol) {
    const metric = ['impact', 'level', 'stockmojo'].includes(s.metric) ? s.metric : 'stockmojo'
    const root = String(s.root || '').trim().toUpperCase() || rootOf(chartSymbol) || 'NIFTY'
    return {
      root,
      exchange: String(s.exchange || '').trim().toUpperCase() || (BSE_ROOTS.has(root) ? 'BFO' : 'NFO'),
      // Blank: the server picks the nearest listed expiry on or after each session.
      expiry: String(s.expiry || '').trim().toUpperCase(),
      window: Math.min(4, Math.max(0, Math.floor(Number(s.window ?? 2)))),
      mode: s.strikeMode === 'fixed' ? 'fixed' : 'auto',
      priceOn: ['spot', 'future', 'synthetic'].includes(s.priceOn) ? s.priceOn : 'spot',
      metric,
      // The kept days hold the total vega change on the nearest expiry.
      past: s.past !== false && metric === 'stockmojo' && !String(s.expiry || '').trim(),
      // Follow Chart History: every session the chart has loaded (up to 30),
      // so scrolling back, which loads older candles, brings their vega too.
      lookback:
        s.history !== true
          ? 1
          : s.follow !== false
            ? 30
            : Math.min(5, Math.max(1, Math.floor(Number(s.lookback) || 1))),
    }
  }

  function sessions(bars, c) {
    const out = []
    let cur = null
    for (let i = 0; i < bars.length; i++) {
      const day = dayOf(bars[i].time)
      if (!cur || cur.day !== day) {
        cur = { day, first: i, last: i }
        out.push(cur)
      } else cur.last = i
    }
    return out.map((s) => ({ ...s, date: isoOfDay(s.day), expiry: c.expiry || 'AUTO' }))
  }

  // The days to ask for next, [first, last] as day numbers, or null when the
  // chart's sessions are all covered: the newest first, then further back.
  function nextPast(past, first, last) {
    if (first > last) return null
    const back = (to) => [Math.max(to - MOST_DAYS + 1, Math.min(first, to - LEAST_DAYS + 1)), to]
    if (past.from == null) return back(last)
    if (last > past.to) return [Math.max(past.to + 1, last - MOST_DAYS + 1), last]
    if (first < past.from && !past.done) return back(past.from - 1)
    return null
  }

  // One session's readings, whichever way they came: {time, ce, pe, ...}.
  function fromPage(d, metric) {
    const level = metric === 'level'
    // The level reading is shaded from its own opening value; the change readings from 0.
    const first = (xs) => xs.find((x) => x != null) ?? 0
    const strikes = [...(d.call_strikes || d.strikes || []), ...(d.put_strikes || [])]
    return {
      time: d.time,
      ce: level ? d.ce_level : d.ce_impact,
      pe: level ? d.pe_level : d.pe_impact,
      synth: d.synthetic_future,
      base: level ? Math.round(((first(d.ce_level) + first(d.pe_level)) / 2) * 100) / 100 : 0,
      atm: d.atm,
      avgCe: d.avg_ce_vega,
      avgPe: d.avg_pe_vega,
      kLo: strikes.length ? Math.min(...strikes) : null,
      kHi: strikes.length ? Math.max(...strikes) : null,
      // 1: StockMojo's own data; 0: OpenAlgo's calculation (another reading, or a commodity).
      src: d.source === 'stockmojo' ? 1 : 0,
      minute: d.data_time ? d.data_time.slice(11, 16) : null,
    }
  }
  const fromKept = (d) => ({
    time: d.time, ce: d.ce, pe: d.pe, base: 0, atm: d.atm, avgCe: d.avg_ce_vega, avgPe: d.avg_pe_vega, kLo: d.low, kHi: d.high, src: 0, minute: null,
  })

  let csrf = null
  async function csrfToken() {
    if (csrf) return csrf
    const r = await fetch('/auth/csrf-token', { credentials: 'same-origin' })
    csrf = (await r.json()).csrf_token
    return csrf
  }

  // The pane's title is at its top left, so a box there starts below it.
  const boxAt = (position) => ({ position, margin: /^top-(left|center)$/.test(position) ? 26 : 8, cellWidth: 'auto', cellHeight: 15, fontSize: 10 })
  const num = (v, dp = 2) => (v == null || !Number.isFinite(v) ? '-' : v.toFixed(dp))
  const sel = (key, label, def, options, extra = {}) => ({ key, type: 'select', label, default: def, options, group: 'Contract', ...extra })

  registerIndicator({
    id: 'custom-vega-window',
    name: 'Vega Analysis (strike window)',
    category: 'Options',
    placement: 'pane',
    inputs: [
      sel('metric', 'Reading', 'stockmojo', [
        { value: 'stockmojo', label: 'Total vega change (OTM ±15)' },
        { value: 'impact', label: 'Vega impact' },
        { value: 'level', label: 'Vega level' },
      ]),
      { key: 'root', type: 'text', label: 'Option Root', default: '', group: 'Contract', tooltip: "Blank: the chart's own underlying (NIFTY, BANKNIFTY, SENSEX ...)." },
      { key: 'exchange', type: 'text', label: 'Option Exchange', default: '', group: 'Contract', tooltip: 'Blank: BFO for SENSEX and BANKEX, NFO for the rest.' },
      { key: 'expiry', type: 'text', label: 'Expiry (e.g. 02DEC26)', default: '', group: 'Contract', tooltip: 'Blank: the nearest listed expiry on or after each session (the weekly, or the monthly where there is no weekly).' },
      sel('strikeMode', 'Strike', 'auto', [
        { value: 'auto', label: 'Auto (latest ATM)' },
        { value: 'fixed', label: 'Fixed (first-candle ATM)' },
      ], { tooltip: 'On a past day Auto uses the ATM at the end of that day, which nobody knew that morning. To judge an old signal choose Fixed: it uses the ATM of the first minute.' }),
      { key: 'window', type: 'number', label: 'Strikes around ATM (±)', default: 2, min: 0, max: 4, step: 1, group: 'Contract', tooltip: 'Vega impact and Vega level only. StockMojo always uses ATM and 15 strikes beyond it.' },
      sel('priceOn', 'Price on', 'spot', [
        { value: 'spot', label: 'Spot to expiry' },
        { value: 'future', label: 'Front-month future' },
        { value: 'synthetic', label: 'Synthetic future' },
      ], { tooltip: 'Vega impact and Vega level only. StockMojo prices on the synthetic future.' }),
      { key: 'past', type: 'boolean', label: 'Show Past Days', default: true, group: 'History', tooltip: 'Draws the past days OpenAlgo keeps, and more as you scroll back. For the total vega change on the nearest expiry.' },
      { key: 'history', type: 'boolean', label: 'Load Days Not Kept (slow)', default: false, group: 'History', tooltip: 'On: past days OpenAlgo does not keep, another reading or a typed expiry are fetched from the broker, one day at a time.' },
      { key: 'follow', type: 'boolean', label: 'Follow Chart History', default: true, group: 'History', tooltip: 'For Load Days Not Kept. On: every session on the chart, up to 30. Off: only as many as Sessions says.' },
      { key: 'lookback', type: 'number', label: 'Sessions (today included)', default: 3, min: 1, max: 5, step: 1, group: 'History', tooltip: 'For Load Days Not Kept. Each past session is one request of up to 34 price histories, about 12 s the first time, then cached for hours.' },
      { key: 'showSynth', type: 'boolean', label: 'Show synthetic future on price', default: false, group: 'Display' },
      { key: 'showDiff', type: 'boolean', label: 'Show Put-Call Difference', default: true, group: 'Display' },
      { key: 'showTable', type: 'boolean', label: 'Show details', default: true, group: 'Display' },
      {
        key: 'tablePosition', type: 'select', label: 'Table Position', default: 'top-right', group: 'Display',
        tooltip: 'On the right the table is over the latest candles. The other places keep them in view.',
        options: ['Top', 'Middle', 'Bottom'].flatMap((row) =>
          ['Left', 'Center', 'Right'].map((side) => ({ label: `${row} ${side}`, value: `${row}-${side}`.toLowerCase() }))
        ),
      },
    ],
    plots: [
      { key: 'zero', type: 'line', title: 'Base', style: { color: withAlpha(BASE_COLOR, 0.7), lineWidth: 1 } },
      { key: 'ce', type: 'line', title: 'Call Vega', style: { color: CE_COLOR, lineWidth: 2 } },
      { key: 'pe', type: 'line', title: 'Put Vega', style: { color: PE_COLOR, lineWidth: 2 } },
      { key: 'diff', type: 'line', title: 'Put-Call Difference', style: { color: DIFF_COLOR, lineWidth: 2 } },
      { key: 'synth', type: 'line', title: 'Synthetic Fut', overlay: true, style: { color: BASE_COLOR, lineWidth: 1, lineStyle: 'dashed' } },
      // Hidden columns the table reads.
      { key: 'atm', type: 'line', title: 'ATM', style: { visible: false, color: HIDDEN } },
      { key: 'avgCe', type: 'line', title: 'Avg Call Vega', style: { visible: false, color: HIDDEN } },
      { key: 'avgPe', type: 'line', title: 'Avg Put Vega', style: { visible: false, color: HIDDEN } },
      { key: 'kLo', type: 'line', title: 'Lowest strike', style: { visible: false, color: HIDDEN } },
      { key: 'kHi', type: 'line', title: 'Highest strike', style: { visible: false, color: HIDDEN } },
    ],
    // Each side shaded towards the base: stronger above it, lighter below.
    fills: [
      { between: ['ce', 'zero'], colorUp: withAlpha(CE_COLOR, 0.22), colorDown: withAlpha(CE_COLOR, 0.08), opacity: 1 },
      { between: ['pe', 'zero'], colorUp: withAlpha(PE_COLOR, 0.22), colorDown: withAlpha(PE_COLOR, 0.08), opacity: 1 },
    ],

    attach(ctx) {
      let cancelled = false
      const store = ctx.store
      const pending = new Set()

      async function load(key, body) {
        pending.add(key)
        ctx.setDataStatus?.({ state: 'loading' })
        try {
          const token = await csrfToken()
          const r = await fetch('/vegaanalysis/api/data', {
            method: 'POST',
            credentials: 'same-origin',
            headers: { 'Content-Type': 'application/json', 'X-CSRFToken': token },
            body: JSON.stringify(body),
          })
          const j = await r.json()
          if (cancelled) return
          if (j.status === 'success') {
            store.days.set(key, j.data)
            ctx.setDataStatus?.({ state: 'ready' })
          } else {
            store.days.set(key, { error: j.message, at: Date.now() / 1000 })
            ctx.setDataStatus?.({ state: 'error', error: new Error(j.message || 'Vega analysis could not be loaded') })
          }
          ctx.requestRecompute()
        } catch {
          // A stale CSRF token or a dropped request: fetch a fresh token next time.
          csrf = null
          if (!cancelled) {
            const why = 'Vega analysis could not be loaded. It is tried again in 30 seconds.'
            store.days.set(key, { error: why, at: Date.now() / 1000 })
            ctx.setDataStatus?.({ state: 'error', error: new Error(why) })
            ctx.requestRecompute()
          }
        } finally {
          pending.delete(key)
        }
      }

      // Many kept days in one answer. No broker is asked for them.
      async function loadPast(past, root, mode, minutes, first, last) {
        past.busy = true
        try {
          const query = new URLSearchParams({ underlying: root, from: isoOfDay(first), to: isoOfDay(last), strike_mode: mode, minutes })
          const r = await fetch(`/vegaanalysis/api/history?${query}`, { credentials: 'same-origin', headers: { Accept: 'application/json' } })
          const j = await r.json()
          if (j.status !== 'success') throw new Error(j.message)
          for (const d of j.data.days) past.days.set(dayFromIso(d.date), fromKept(d))
          for (const [date, why] of Object.entries(j.data.missing)) past.missing.set(dayFromIso(date), why)
          // An empty stretch further back is where the kept days begin.
          if (past.from != null && last < past.from && !j.data.days.length && !Object.keys(j.data.missing).length) past.done = true
          past.from = Math.min(past.from ?? first, first)
          past.to = Math.max(past.to ?? last, last)
          past.error = null
        } catch {
          past.error = 'The past days could not be loaded. They are asked for again in 30 seconds.'
          past.retryAt = Date.now() / 1000 + LIVE_REFRESH_S
        } finally {
          past.busy = false
        }
        // The chart may have moved to another symbol meanwhile: its own store is asked for then.
        if (cancelled || store.past !== past) return
        ctx.requestRecompute()
        sync()
      }

      function sync() {
        if (cancelled) return
        const bars = ctx.bars()
        if (!bars || bars.length === 0) return
        const c = cfg(ctx.settings(), ctx.symbol?.())
        store.chartSymbol = ctx.symbol?.()
        const tf = ctx.interval?.() || '1m'
        store.seconds = intervalSeconds(tf)
        const interval = TIMEFRAMES.has(tf) ? tf : '1m'
        // Only the inputs that change the request clear the store; the display toggles do not.
        const sig = JSON.stringify([c.root, c.exchange, c.expiry, c.window, c.mode, c.priceOn, c.metric, interval])
        if (store.sig !== sig) {
          store.sig = sig
          store.days = new Map()
        }
        const minutes = Math.min(1440, Math.max(1, Math.floor(store.seconds / 60)))
        const pastSig = JSON.stringify([c.root, c.mode, minutes])
        if (store.pastSig !== pastSig) {
          store.pastSig = pastSig
          store.past = { days: new Map(), missing: new Map(), from: null, to: null, done: false, busy: false, error: null, retryAt: 0 }
        }
        const now = Date.now() / 1000
        const all = sessions(bars, c)
        const past = store.past
        if (c.past && !past.busy && now >= past.retryAt) {
          // Today is live; on a weekly chart the last candle holds finished days as well.
          const until = store.seconds > DAY_S ? dayOf(now) - 1 : Math.min(all[all.length - 1].day, dayOf(now) - 1)
          const ask = nextPast(past, all[0].day, until)
          if (ask) loadPast(past, c.root, c.mode, minutes, ask[0], ask[1])
        }
        // A candle longer than a day has no session of its own to load.
        if (store.seconds > DAY_S) return
        // The page's own answer, a day at a time: the latest session, and the
        // earlier ones that are not kept when Load Days Not Kept is on.
        const list = all.slice(-c.lookback).filter((s, n, some) => {
          if (!c.past || s.date === isoDay(now)) return true
          const latest = n === some.length - 1
          // The kept days carry no synthetic future, so the latest is loaded for it.
          if (latest && ctx.settings().showSynth === true) return true
          const known = past.from != null && s.day >= past.from && s.day <= past.to
          if (!known) return latest && past.error != null
          return !past.days.has(s.day) && (latest || !past.missing.has(s.day))
        })
        if (!list.length) return
        // Past sessions load one at a time, newest first: each is up to 34
        // price histories, and thirty at once would hold the broker queue
        // for minutes. Today is never held back by them.
        let pastBusy = list.some((s, n) => n !== list.length - 1 && pending.has(`${s.date}|${s.expiry}`))
        list
          .map((s, n) => [s, n])
          .reverse()
          .forEach(([s, n]) => {
          const key = `${s.date}|${s.expiry}`
          const today = s.date === isoDay(now)
          const have = store.days.get(key)
          const stale =
            (today && marketOpen(now) && (!store.lastLive || now - store.lastLive >= LIVE_REFRESH_S)) ||
            // A failed load is tried again after a minute rather than left blank.
            (have?.error && now - (have.at || 0) >= LIVE_REFRESH_S)
          if (pending.has(key) || (have && !stale)) return
          if (!today) {
            if (pastBusy) return
            pastBusy = true
          }
          if (today) store.lastLive = now
          load(key, {
            underlying: c.root,
            exchange: c.exchange,
            expiry_date: s.expiry,
            interval,
            date: s.date,
            window: c.window,
            strike_mode: c.mode,
            price_on: c.priceOn,
            method: c.metric === 'stockmojo' ? 'stockmojo' : 'impact',
          })
        })
      }
      sync()
      const timer = setInterval(sync, 3000)
      // A new minute recorded for this underlying (the Writer Flow recorder
      // announces each one): refresh today now instead of at the next poll.
      // The 60 s poll stays as the safety net.
      const stopHearing =
        typeof onServerEvent === 'function'
          ? onServerEvent('writer_flow_update', (data) => {
              if (cancelled || document.hidden || !data) return
              if (data.underlying !== cfg(ctx.settings(), ctx.symbol?.()).root) return
              store.lastLive = 0
              sync()
            })
          : null

      let point = null
      const yOf = (rc, v) => (v == null ? null : rc.priceScale.priceToY(v))
      const tip = {
        zOrder() {
          return 'top'
        },
        hitTest(x, y, rc) {
          const h = store.hover
          if (!h) return null
          const i = barAt(rc, h.times, x)
          if (i < 0) return null
          const ys = [yOf(rc, h.out.ce[i]), yOf(rc, h.out.pe[i])].filter((v) => v != null && Number.isFinite(v))
          if (!ys.length) return null
          const distance = Math.min(...ys.map((v) => Math.abs(v - y)))
          if (distance > HOVER_PX) return null
          point = { x, y }
          return { externalId: `${HOVER_ID}${i}`, zOrder: 'top', distance }
        },
        draw(c, rc) {
          const id = typeof rc.hoverId === 'string' ? rc.hoverId : ''
          const h = store.hover
          if (!id.startsWith(HOVER_ID) || !h || !point) return
          const i = Number(id.slice(HOVER_ID.length))
          const o = h.out
          const ce = o.ce[i]
          const pe = o.pe[i]
          if (ce == null && pe == null) return
          const diff = ce != null && pe != null ? pe - ce : null
          const what = h.metric === 'stockmojo' ? 'Total vega change since the open' : h.metric === 'level' ? 'Vega level' : 'Vega impact'
          const lines = [
            { text: hhmm(h.times[i]) },
            { text: `Call ${num(ce)}`, color: CE_COLOR },
            { text: `Put ${num(pe)}`, color: PE_COLOR },
            {
              text: diff == null || Math.abs(diff) < 0.01 ? 'Level' : `${diff > 0 ? 'Put' : 'Call'} leading by ${Math.abs(diff).toFixed(2)}`,
              color: diff == null ? undefined : diff > 0 ? PE_COLOR : CE_COLOR,
            },
            { text: o.kLo[i] == null ? `ATM ${o.atm[i] ?? '-'}` : `ATM ${o.atm[i] ?? '-'}, strikes ${num(o.kLo[i], 0)}-${num(o.kHi[i], 0)}` },
            { text: what },
          ]
          const src = h.source
          if (src) {
            lines.push({ text: src.src === 1 ? `Data: StockMojo${src.minute ? `, last minute ${src.minute}` : ''}` : "Data: OpenAlgo's own calculation" })
          }
          drawTip(c, rc, point.x, point.y, lines)
        },
      }
      if (typeof ctx.addPrimitive === 'function') ctx.addPrimitive(tip)
      return () => {
        cancelled = true
        clearInterval(timer)
        stopHearing?.()
        if (typeof ctx.removePrimitive === 'function') ctx.removePrimitive(tip)
      }
    },

    calc(bars, settings, store) {
      const n = bars.length
      const col = () => new Array(n).fill(null)
      const out = { zero: col(), ce: col(), pe: col(), diff: col(), synth: col(), atm: col(), avgCe: col(), avgPe: col(), kLo: col(), kHi: col(), src: col(), srcMin: col(), err: col(), shown: col(), left: col(), why: col() }
      // Where the latest session's lines came from, for the hover tip.
      let source = null
      if (n === 0 || !store?.days) return out
      const c = cfg(settings, store.chartSymbol)
      const list = sessions(bars, c)
      const seconds = store.seconds || 60
      const past = c.past ? store.past : null
      const loaded = new Map()
      for (const s of list.slice(-c.lookback)) {
        const d = store.days.get(`${s.date}|${s.expiry}`)
        if (d?.time) loaded.set(s.day, d)
        // The latest session's reason goes on the last bar, for the table.
        else if (d?.error && s === list[list.length - 1]) out.err[n - 1] = reasonId(d.error)
      }
      const place = (i, d, at) => {
        out.zero[i] = d.base
        out.ce[i] = at.ce
        out.pe[i] = at.pe
        if (settings.showDiff === true && at.ce != null && at.pe != null) out.diff[i] = Math.round((at.pe - at.ce) * 100) / 100
        if (settings.showSynth === true) out.synth[i] = at.synth
        out.atm[i] = d.atm
        out.avgCe[i] = d.avgCe
        out.avgPe[i] = d.avgPe
        out.kLo[i] = d.kLo
        out.kHi[i] = d.kHi
        out.src[i] = d.src
        out.srcMin[i] = d.minute ? Number(d.minute.slice(0, 2)) * 100 + Number(d.minute.slice(3)) : null
        source = { src: d.src, minute: d.minute }
      }
      let shown = 0
      if (seconds > DAY_S) {
        // A week or a month shows the last kept day inside it.
        const kept = [...(past?.days || [])].sort((a, b) => a[0] - b[0])
        let k = 0
        for (let i = 0; i < n; i++) {
          const end = i + 1 < n ? dayOf(bars[i + 1].time) : dayOf(bars[i].time + seconds)
          while (k < kept.length && kept[k][0] < dayOf(bars[i].time)) k++
          let day = null
          while (k < kept.length && kept[k][0] < end) day = kept[k++][1]
          if (!day) continue
          const z = day.time.length - 1
          place(i, day, { ce: day.ce[z], pe: day.pe[z], synth: null })
          shown++
        }
      } else {
        for (const s of list) {
          const page = loaded.get(s.day)
          const d = page ? fromPage(page, c.metric) : past?.days.get(s.day)
          if (!d) continue
          shown++
          const at = { ce: null, pe: null, synth: null }
          let k = 0
          for (let i = s.first; i <= s.last; i++) {
            // A candle carries the last reading inside it, and never a later
            // one: in a replay the last candle is not the end of the day.
            const end = bars[i].time + Math.max(60, seconds)
            for (; k < d.time.length && d.time[k] < end; k++) {
              if (d.ce[k] != null) at.ce = d.ce[k]
              if (d.pe[k] != null) at.pe = d.pe[k]
              if (d.synth?.[k] != null) at.synth = d.synth[k]
            }
            if (at.ce != null || at.pe != null) place(i, d, at)
          }
        }
      }
      if (past) {
        out.shown[n - 1] = shown
        const onChart = new Set(list.map((s) => s.day))
        const left = [...past.missing.keys()].filter((day) => onChart.has(day) && !loaded.has(day)).sort((a, b) => b - a)
        out.left[n - 1] = left.length
        if (past.error) out.why[n - 1] = reasonId(past.error)
        // The reason only while that day is near: it widens the box over the candles.
        else if (left.length && left[0] >= (list[Math.max(0, list.length - NEAR_SESSIONS)]?.day ?? 0)) out.why[n - 1] = reasonId(`${dayName(left[0])}: ${past.missing.get(left[0])}`)
        else if (past.from != null && !past.days.size) out.why[n - 1] = reasonId(`No past days are kept for ${c.root} yet.`)
      }
      if (store) store.hover = { times: bars.map((b) => b.time), out, metric: c.metric, source }
      return out
    },

    table({ bars, values, settings }) {
      if (settings.showTable === false || bars.length === 0) return null
      const options = boxAt(settings.tablePosition)
      let i = bars.length - 1
      while (i > 0 && values.ce[i] == null) i--
      const ce = values.ce[i]
      const pe = values.pe[i]
      const c = cfg(settings)
      const reading = c.metric === 'stockmojo' ? 'Vega change' : c.metric === 'level' ? 'Vega level' : 'Vega impact'
      const row = (k, v, color) => [
        { text: k, textColor: '#9aa4b2', bgColor: 'rgba(15,17,26,0.85)', align: 'left' },
        { text: v, textColor: color || '#e6e9ef', bgColor: 'rgba(15,17,26,0.85)', align: 'left' },
      ]
      const errId = values.err?.[bars.length - 1]
      const reason = errId ? REASONS.get(errId) || 'Vega analysis could not be loaded.' : null
      if (ce == null && pe == null) {
        const wait = reason || (c.metric === 'stockmojo' ? "Loading the vega lines" : 'Fetching price histories, about 12 s the first time')
        return { rows: [row(reading, wait, reason ? '#f0b429' : undefined)], options }
      }
      const diff = ce != null && pe != null ? pe - ce : null
      const lead = diff == null || Math.abs(diff) < 0.01 ? 'level' : `${diff > 0 ? 'Put' : 'Call'} leading by ${Math.abs(diff).toFixed(2)}`
      const rows = [
        row(reading, values.kLo[i] == null ? `ATM ${values.atm[i] ?? '-'}` : `ATM ${values.atm[i] ?? '-'}  ${num(values.kLo[i], 0)}-${num(values.kHi[i], 0)}`),
        row('Call / Put', `${num(ce)} / ${num(pe)}`),
        row('Lead', lead, diff == null ? undefined : diff > 0 ? PE_COLOR : CE_COLOR),
        row('Avg vega C/P', `${num(values.avgCe[i])} / ${num(values.avgPe[i])}`),
      ]
      const src = values.src[i]
      const m = values.srcMin[i]
      const minute = m == null ? '' : `, last minute ${String(Math.floor(m / 100)).padStart(2, '0')}:${String(m % 100).padStart(2, '0')}`
      if (src === 1) rows.push(row('Data', `StockMojo${minute}`))
      else if (c.metric === 'stockmojo') rows.push(row('Data', "OpenAlgo's own calculation"))
      const end = bars.length - 1
      const why = values.why?.[end] ? REASONS.get(values.why[end]) : null
      const left = values.left?.[end]
      if (values.shown?.[end] > 1 || why) rows.push(row('Days', `${values.shown[end]} shown${left ? `, ${left} left out` : ''}`))
      if (why) rows.push(row(left ? 'Left out' : 'Past days', why, '#f0b429'))
      // Today could not be read: the lines shown are an earlier session's.
      if (reason) rows.push(row('Today', reason, '#f0b429'))
      return { rows, options }
    },
  })
}
