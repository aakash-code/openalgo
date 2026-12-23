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

export default function ({ registerIndicator, zonedDayIndex, DEFAULT_TIMEZONE, withAlpha, onServerEvent }) {
  // StockMojo's own line colours, so the two charts read alike.
  const CE_COLOR = '#4caf50'
  const PE_COLOR = '#f5695f'
  const DIFF_COLOR = '#8b5cf6'
  const BASE_COLOR = '#6b7280'
  const HIDDEN = 'rgba(0,0,0,0)'
  const MONTHS = ['JAN', 'FEB', 'MAR', 'APR', 'MAY', 'JUN', 'JUL', 'AUG', 'SEP', 'OCT', 'NOV', 'DEC']
  const IST = 19800
  const TIMEFRAMES = new Set(['1m', '3m', '5m', '15m'])
  // StockMojo's own page refreshes its live lines every 30 seconds.
  const LIVE_REFRESH_S = 30
  // Why a session could not be drawn, by number: a table reads only value
  // columns, so the latest session's reason travels as its number. A handful
  // of fixed sentences, kept to a bound all the same.
  const REASONS = []
  const reasonId = (text) => {
    const at = REASONS.indexOf(text)
    if (at >= 0) return at + 1
    if (REASONS.length >= 50) REASONS.shift()
    REASONS.push(text)
    return REASONS.length
  }

  const istParts = (t) => {
    const d = new Date((t + IST) * 1000)
    return { y: d.getUTCFullYear(), m: d.getUTCMonth(), d: d.getUTCDate(), wd: d.getUTCDay(), hm: d.getUTCHours() * 100 + d.getUTCMinutes() }
  }
  const isoDay = (t) => {
    const p = istParts(t)
    return `${p.y}-${String(p.m + 1).padStart(2, '0')}-${String(p.d).padStart(2, '0')}`
  }
  // Option session hours on a weekday (to 15:45, and one read after it); outside them a live session is not re-polled.
  function marketOpen(nowSec) {
    const p = istParts(nowSec)
    return p.wd >= 1 && p.wd <= 5 && p.hm >= 915 && p.hm <= 1546
  }

  const BSE_ROOTS = new Set(['SENSEX', 'BANKEX', 'SENSEX50'])
  // The underlying a chart symbol belongs to: NIFTY, NIFTY29DEC26FUT and
  // NIFTY01DEC2625600CE all give NIFTY.
  function rootOf(symbol) {
    const sym = String(symbol || '').trim().toUpperCase()
    const m = /^([A-Z&-]+?)\d{2}[A-Z]{3}\d{2}/.exec(sym)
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
      // Follow Chart History: every session the chart has loaded (up to 30),
      // so scrolling back, which loads older candles, brings their vega too.
      lookback:
        s.history !== true
          ? 1
          : s.follow !== false
            ? 30
            : Math.min(5, Math.max(1, Math.floor(Number(s.lookback) || 1))),
      zone: DEFAULT_TIMEZONE,
    }
  }

  function sessions(bars, c) {
    const out = []
    let cur = null
    for (let i = 0; i < bars.length; i++) {
      const day = zonedDayIndex(bars[i].time, c.zone)
      if (!cur || cur.day !== day) {
        cur = { day, first: i, last: i }
        out.push(cur)
      } else cur.last = i
    }
    return out.slice(-c.lookback).map((s) => ({
      ...s,
      date: isoDay(bars[s.first].time),
      expiry: c.expiry || 'AUTO',
    }))
  }

  let csrf = null
  async function csrfToken() {
    if (csrf) return csrf
    const r = await fetch('/auth/csrf-token', { credentials: 'same-origin' })
    csrf = (await r.json()).csrf_token
    return csrf
  }

  const num = (v, dp = 2) => (v == null || !Number.isFinite(v) ? '-' : v.toFixed(dp))
  const sel = (key, label, def, options, extra = {}) => ({ key, type: 'select', label, default: def, options, group: 'Contract', ...extra })

  registerIndicator({
    id: 'custom-vega-window',
    name: 'Vega Analysis (strike window)',
    category: 'Options',
    placement: 'pane',
    inputs: [
      sel('metric', 'Reading', 'stockmojo', [
        { value: 'stockmojo', label: 'StockMojo (total vega change, OTM ±15)' },
        { value: 'impact', label: 'Vega impact' },
        { value: 'level', label: 'Vega level' },
      ]),
      { key: 'root', type: 'text', label: 'Option Root', default: '', group: 'Contract', tooltip: "Blank: the chart's own underlying (NIFTY, BANKNIFTY, SENSEX ...)." },
      { key: 'exchange', type: 'text', label: 'Option Exchange', default: '', group: 'Contract', tooltip: 'Blank: BFO for SENSEX and BANKEX, NFO for the rest.' },
      { key: 'expiry', type: 'text', label: 'Expiry (e.g. 02DEC26)', default: '', group: 'Contract', tooltip: 'Blank: the nearest listed expiry on or after each session (the weekly, or the monthly where there is no weekly).' },
      sel('strikeMode', 'Strike', 'auto', [
        { value: 'auto', label: 'Auto (latest ATM)' },
        { value: 'fixed', label: 'Fixed (first-candle ATM)' },
      ]),
      { key: 'window', type: 'number', label: 'Strikes around ATM (±)', default: 2, min: 0, max: 4, step: 1, group: 'Contract', tooltip: 'Vega impact and Vega level only. StockMojo always uses ATM and 15 strikes beyond it.' },
      sel('priceOn', 'Price on', 'spot', [
        { value: 'spot', label: 'Spot to expiry' },
        { value: 'future', label: 'Front-month future' },
        { value: 'synthetic', label: 'Synthetic future' },
      ], { tooltip: 'Vega impact and Vega level only. StockMojo prices on the synthetic future.' }),
      { key: 'history', type: 'boolean', label: 'Load Past Sessions', default: false, group: 'History', tooltip: 'On: also draw earlier sessions, as many as Sessions says. Off: today only.' },
      { key: 'follow', type: 'boolean', label: 'Follow Chart History', default: true, group: 'History', tooltip: 'On: every session on the chart gets its vega, up to 30; scroll back and the older sessions load one by one. Off: only as many as Sessions says.' },
      { key: 'lookback', type: 'number', label: 'Sessions (today included)', default: 3, min: 1, max: 5, step: 1, group: 'History', tooltip: 'Each past session is one request of up to 34 price histories, about 12 s the first time, then cached for hours.' },
      { key: 'showSynth', type: 'boolean', label: 'Show synthetic future on price', default: false, group: 'Display' },
      { key: 'showDiff', type: 'boolean', label: 'Show Put-Call Difference', default: true, group: 'Display' },
      { key: 'showTable', type: 'boolean', label: 'Show details', default: true, group: 'Display' },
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

      function sync() {
        if (cancelled) return
        const bars = ctx.bars()
        if (!bars || bars.length === 0) return
        const c = cfg(ctx.settings(), ctx.symbol?.())
        store.chartSymbol = ctx.symbol?.()
        const tf = ctx.interval?.() || '1m'
        const interval = TIMEFRAMES.has(tf) ? tf : '1m'
        // Only the inputs that change the request clear the store; the display toggles do not.
        const sig = JSON.stringify([c.root, c.exchange, c.expiry, c.window, c.mode, c.priceOn, c.metric, interval])
        if (store.sig !== sig) {
          store.sig = sig
          store.days = new Map()
        }
        const now = Date.now() / 1000
        const list = sessions(bars, c)
        // Past sessions load one at a time, newest first: each is up to 34
        // price histories, and thirty at once would hold the broker queue
        // for minutes. Today is never held back by them.
        let pastBusy = list.some((s, n) => n !== list.length - 1 && pending.has(`${s.date}|${s.expiry}`))
        list
          .map((s, n) => [s, n])
          .reverse()
          .forEach(([s, n]) => {
          const key = `${s.date}|${s.expiry}`
          const today = n === list.length - 1 && s.date === isoDay(now)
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
      const out = { zero: col(), ce: col(), pe: col(), diff: col(), synth: col(), atm: col(), avgCe: col(), avgPe: col(), kLo: col(), kHi: col(), src: col(), srcMin: col(), err: col() }
      // Where the latest session's lines came from, for the hover tip.
      let source = null
      if (n === 0 || !store?.days) return out
      const c = cfg(settings, store.chartSymbol)
      const list = sessions(bars, c)
      const latest = list[list.length - 1]
      for (const s of list) {
        const d = store.days.get(`${s.date}|${s.expiry}`)
        // The latest session's reason goes on the last bar, for the table.
        if (d?.error && s === latest) out.err[n - 1] = reasonId(d.error)
        if (!d || d.error || !d.time) continue
        const ceVals = c.metric === 'level' ? d.ce_level : d.ce_impact
        const peVals = c.metric === 'level' ? d.pe_level : d.pe_impact
        // The level reading is shaded from its own opening value; the change readings from 0.
        let base = 0
        if (c.metric === 'level') {
          const first = (xs) => xs.find((x) => x != null) ?? 0
          base = Math.round(((first(d.ce_level) + first(d.pe_level)) / 2) * 100) / 100
        }
        const allK = [...(d.call_strikes || d.strikes || []), ...(d.put_strikes || [])]
        const kLo = allK.length ? Math.min(...allK) : null
        const kHi = allK.length ? Math.max(...allK) : null
        const byTime = new Map(d.time.map((t, i) => [t, i]))
        // 1: StockMojo's own data; 0: OpenAlgo's calculation (another reading, or a commodity).
        const src = d.source === 'stockmojo' ? 1 : 0
        const srcMin = d.data_time ? Number(d.data_time.slice(11, 13)) * 100 + Number(d.data_time.slice(14, 16)) : null
        source = { src, minute: d.data_time ? d.data_time.slice(11, 16) : null }
        let lastCe = null
        let lastPe = null
        let lastSyn = null
        for (let i = s.first; i <= s.last; i++) {
          const k = byTime.get(bars[i].time)
          if (k != null) {
            if (ceVals[k] != null) lastCe = ceVals[k]
            if (peVals[k] != null) lastPe = peVals[k]
            if (d.synthetic_future?.[k] != null) lastSyn = d.synthetic_future[k]
          }
          if (lastCe == null && lastPe == null) continue
          out.zero[i] = base
          out.ce[i] = lastCe
          out.pe[i] = lastPe
          if (settings.showDiff === true && lastCe != null && lastPe != null) out.diff[i] = Math.round((lastPe - lastCe) * 100) / 100
          if (settings.showSynth === true) out.synth[i] = lastSyn
          out.atm[i] = d.atm
          out.avgCe[i] = d.avg_ce_vega
          out.avgPe[i] = d.avg_pe_vega
          out.kLo[i] = kLo
          out.kHi[i] = kHi
          out.src[i] = src
          out.srcMin[i] = srcMin
        }
      }
      if (store) store.hover = { times: bars.map((b) => b.time), out, metric: c.metric, source }
      return out
    },

    table({ bars, values, settings }) {
      if (settings.showTable === false || bars.length === 0) return null
      let i = bars.length - 1
      while (i > 0 && values.ce[i] == null) i--
      const ce = values.ce[i]
      const pe = values.pe[i]
      const c = cfg(settings)
      const reading = c.metric === 'stockmojo' ? 'StockMojo' : c.metric === 'level' ? 'Vega level' : 'Vega impact'
      const row = (k, v, color) => [
        { text: k, textColor: '#9aa4b2', bgColor: 'rgba(15,17,26,0.85)', align: 'left' },
        { text: v, textColor: color || '#e6e9ef', bgColor: 'rgba(15,17,26,0.85)', align: 'left' },
      ]
      const errId = values.err?.[bars.length - 1]
      const reason = errId ? REASONS[errId - 1] || 'Vega analysis could not be loaded.' : null
      if (ce == null && pe == null) {
        const wait = reason || (c.metric === 'stockmojo' ? "Loading StockMojo's data" : 'Fetching price histories, about 12 s the first time')
        return { rows: [row(reading, wait, reason ? '#f0b429' : undefined)], options: { position: 'top-right', cellWidth: 'auto', cellHeight: 15, fontSize: 10 } }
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
      // Today could not be read: the lines shown are an earlier session's.
      if (reason) rows.push(row('Today', reason, '#f0b429'))
      return { rows, options: { position: 'top-right', cellWidth: 'auto', cellHeight: 15, fontSize: 10 } }
    },
  })
}
