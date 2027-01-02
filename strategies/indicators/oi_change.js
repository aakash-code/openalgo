/**
 * OI Change.
 *
 * Two bars side by side on every candle: call open interest added or closed in it
 * (red) and put open interest (green), with the chart's price as a dashed line.
 * Above zero positions were added, below zero they were closed.
 *
 * - The first candle of a day is measured from the close before.
 * - An index has no candles after 15:30, so on its own chart the options' last
 *   minutes are not shown; a futures or option chart has them.
 * - Expiries are chosen by nearness, so a chart left open rolls to the next one by
 *   itself; the pane names the dates it is showing.
 * - Strikes: every one, or a number either side of ATM. The window is fixed for a
 *   day around that day's last price. Strikes typed in replace it.
 * - Past days come from the days OpenAlgo keeps (NIFTY and SENSEX), more of them as
 *   the chart is scrolled back; today from its own minute record. No broker is asked.
 */

const IST = 19800
const DAY_S = 86400
const REFRESH_S = 30
const MOST_DAYS = 365
const MOST_DAYS_CUSTOM = 45
const LEAST_DAYS = 45
const HOVER_ID = 'oi-change-bar:'
const EXPIRIES = ['Nearest Expiry', '2nd Expiry', '3rd Expiry', '4th Expiry', '5th Expiry', '6th Expiry']

const dayOf = (t) => Math.floor((t + IST) / DAY_S)
const isoOfDay = (day) => new Date(day * DAY_S * 1000).toISOString().slice(0, 10)
const shortDate = (iso) => new Date(`${iso}T00:00:00Z`).toLocaleDateString('en-GB', { day: '2-digit', month: 'short', timeZone: 'UTC' })

/** Lakh, or crore from 100 lakh: 13.94L, -1.25Cr. */
export function formatQty(value) {
  if (value == null || !Number.isFinite(value)) return '-'
  const n = Math.abs(value)
  const sign = value < 0 ? '-' : ''
  return n >= 1e7 ? `${sign}${(n / 1e7).toFixed(2)}Cr` : `${sign}${(n / 1e5).toFixed(2)}L`
}

const axisLabel = (value) => {
  const lakh = value / 1e5
  return Math.abs(lakh) >= 100 ? `${+(lakh / 100).toFixed(1)}Cr` : `${+lakh.toFixed(1)}L`
}

/** NIFTY, NIFTY29DEC26FUT and NIFTY01DEC2625600CE all give NIFTY. */
export function rootOf(symbol) {
  const sym = String(symbol || '').trim().toUpperCase()
  const m = /^([A-Z0-9&-]+?)\d{2}(?:JAN|FEB|MAR|APR|MAY|JUN|JUL|AUG|SEP|OCT|NOV|DEC)\d{2}/.exec(sym)
  return m ? m[1] : sym
}

function intervalSeconds(code) {
  const m = /^(\d*)\s*([smhHdDwWMQY])/.exec(String(code || '1m'))
  if (!m) return 60
  const unit = { s: 1, m: 60, h: 3600, H: 3600, d: DAY_S, D: DAY_S, w: 7 * DAY_S, W: 7 * DAY_S, M: 31 * DAY_S, Q: 92 * DAY_S, Y: 366 * DAY_S }[m[2]]
  return (Number(m[1]) || 1) * unit
}

/** "25300, 25400-25600" as numbers; a range takes every 50 between its ends. */
export function strikesTyped(text) {
  const out = new Set()
  for (const part of String(text || '').split(/[\s,;]+/).filter(Boolean)) {
    const m = /^(\d+)(?:-(\d+))?$/.exec(part)
    if (!m) continue
    const from = Number(m[1])
    const to = m[2] ? Number(m[2]) : from
    for (let k = from; k <= to && out.size < 200; k += 50) out.add(k)
  }
  return [...out].filter((k) => k > 0).sort((a, b) => a - b)
}

/**
 * The days' readings as one change a candle. A reading belongs to the candle that
 * holds its time; a candle takes everything added in it, so one longer than a day
 * takes several days. Null where a candle holds no reading. Pure.
 *
 * `span` is a candle's length in seconds. Options trade on after an index's own
 * last candle, and those minutes belong to no candle: added to the last one, they
 * made it several times its size. Without `span` a candle runs to the next.
 */
export function foldBars(times, days, span = Infinity) {
  const call = new Array(times.length).fill(null)
  const put = new Array(times.length).fill(null)
  if (!times.length) return { call, put }
  let b = 0
  for (const day of [...days].sort((x, y) => (x.date < y.date ? -1 : 1))) {
    let c = 0
    let p = 0
    for (let k = 0; k < day.time.length; k++) {
      const t = day.time[k]
      while (b + 1 < times.length && times[b + 1] <= t) b++
      if (t >= times[0] && t < times[b] + span) {
        call[b] = (call[b] ?? 0) + day.call[k] - c
        put[b] = (put[b] ?? 0) + day.put[k] - p
      }
      c = day.call[k]
      p = day.put[k]
    }
  }
  return { call, put }
}

/** The first and last bar on screen, so drawing never walks the whole history. */
function onScreen(rc, times) {
  const xOf = (i) => rc.timeScale.indexToX(rc.dataLayer.timeToIndexFloat(times[i]))
  const edge = (x) => {
    let lo = 0
    let hi = times.length
    while (lo < hi) {
      const mid = (lo + hi) >> 1
      if (xOf(mid) < x) lo = mid + 1
      else hi = mid
    }
    return lo
  }
  const wide = rc.timeScale.barSpacing
  return { xOf, from: Math.max(0, edge(-wide) - 1), to: Math.min(times.length - 1, edge(rc.plotWidth + wide)) }
}

/** The bar with a reading nearest a point, or -1 when none is under it. */
function barAt(rc, view, x) {
  const { xOf, from, to } = onScreen(rc, view.times)
  let best = -1
  for (let i = from; i <= to; i++) if (view.call[i] != null && (best < 0 || Math.abs(xOf(i) - x) < Math.abs(xOf(best) - x))) best = i
  return best >= 0 && Math.abs(xOf(best) - x) <= Math.max(4, rc.timeScale.barSpacing / 2) ? best : -1
}

function drawBox(c, rc, x, y, lines) {
  const dpr = rc.dpr || 1
  c.save()
  c.font = `${11 * dpr}px sans-serif`
  const left = (l) => c.measureText(l.name).width / dpr + (l.color ? 14 : 0)
  const w = Math.max(...lines.map((l) => left(l) + (l.value ? 18 + c.measureText(l.value).width / dpr : 0))) + 16
  const h = lines.length * 16 + 10
  let at = x + 14
  if (at + w > rc.plotWidth - 4) at = x - 14 - w
  at = Math.max(4, at)
  const top = Math.max(4, Math.min(rc.plotHeight - h - 4, y - h / 2))
  c.fillStyle = rc.theme?.background || '#131722'
  c.strokeStyle = rc.theme?.grid || '#2a2e39'
  c.lineWidth = dpr
  c.beginPath()
  c.roundRect(at * dpr, top * dpr, w * dpr, h * dpr, 4 * dpr)
  c.fill()
  c.stroke()
  c.textBaseline = 'middle'
  lines.forEach((l, k) => {
    const row = top + 5 + k * 16 + 8
    if (l.color) {
      c.fillStyle = l.color
      c.fillRect((at + 8) * dpr, (row - (l.dash ? 1 : 4)) * dpr, 8 * dpr, (l.dash ? 2 : 8) * dpr)
    }
    c.fillStyle = rc.theme?.axisText || '#d1d4dc'
    c.textAlign = 'left'
    c.fillText(l.name, (at + 8 + (l.color ? 14 : 0)) * dpr, row * dpr)
    if (l.value) {
      c.textAlign = 'right'
      c.fillText(l.value, (at + w - 8) * dpr, row * dpr)
    }
  })
  c.restore()
}

export default function ({ registerIndicator, onServerEvent }) {
  const HIDDEN = 'rgba(0,0,0,0)'

  function cfg(settings, symbol) {
    const typed = String(settings.underlying || '').trim().toUpperCase()
    const ranks = EXPIRIES.map((_, i) => i + 1).filter((n) => settings[`expiry${n}`] === true)
    const calls = strikesTyped(settings.calls)
    const puts = strikesTyped(settings.puts)
    return {
      underlying: (typed || rootOf(symbol)).replace(/[^A-Z0-9&-]/g, ''),
      ranks: ranks.length ? ranks : [1],
      strikes: ['15', '10', '5'].includes(String(settings.strikes)) ? String(settings.strikes) : '0',
      calls,
      puts,
      most: calls.length || puts.length ? MOST_DAYS_CUSTOM : MOST_DAYS,
    }
  }

  // The days to ask for next, [first, last]: the newest first, then further back.
  function nextDays(held, first, last, most) {
    const back = (to) => [Math.max(to - most + 1, Math.min(first, to - LEAST_DAYS + 1)), to]
    if (held.from == null) return back(last)
    if (first < held.from && !held.done) return back(held.from - 1)
    return null
  }

  registerIndicator({
    id: 'custom-oi-change',
    name: 'OI Change',
    category: 'Options',
    placement: 'pane',
    noTimeframe: true,

    inputs: [
      { key: 'underlying', type: 'text', label: 'Underlying', default: '', group: 'Instrument', tooltip: "Blank: the chart's own underlying. Past days are kept for NIFTY and SENSEX." },
      ...EXPIRIES.map((label, i) => ({
        key: `expiry${i + 1}`,
        type: 'boolean',
        label,
        default: i === 0,
        group: 'Expiries Included',
        ...(i === 0 ? { tooltip: 'Tick one or more; their open interest is added up. The pane names the dates.' } : {}),
      })),
      {
        key: 'strikes', type: 'select', label: 'Strikes Above/Below ATM', default: 'All', group: 'Strikes',
        options: [{ value: 'All', label: 'All' }, { value: '15', label: '15' }, { value: '10', label: '10' }, { value: '5', label: '5' }],
        tooltip: "Fixed for each day around that day's last price.",
      },
      { key: 'calls', type: 'text', label: 'Custom Call Strikes', default: '', group: 'Strikes', tooltip: 'Such as 25300, 25400-25600. With any strike typed here or below, only the typed strikes count.' },
      { key: 'puts', type: 'text', label: 'Custom Put Strikes', default: '', group: 'Strikes' },
      { key: 'price', type: 'boolean', label: 'Show Price Line', default: true, group: 'Display' },
      { key: 'callColor', type: 'color', label: 'Call Bar', default: '#E3A6A6', group: 'Display' },
      { key: 'putColor', type: 'color', label: 'Put Bar', default: '#72C9A1', group: 'Display' },
    ],

    plots: [
      // Their bars are drawn below, side by side; these carry the axis and the readings.
      { key: 'call', type: 'histogram', title: 'Call OI Chg', priceFormat: { type: 'custom', formatter: axisLabel }, style: { color: '#E3A6A6', base: 0, priceLineVisible: false, lastValueVisible: false }, colorBy: () => HIDDEN },
      { key: 'put', type: 'histogram', title: 'Put OI Chg', priceFormat: { type: 'custom', formatter: axisLabel }, style: { color: '#72C9A1', base: 0, priceLineVisible: false, lastValueVisible: false }, colorBy: () => HIDDEN },
      { key: 'price', type: 'line', title: 'Price', priceScaleId: 'overlay:oi-change-price', style: { color: '#CF4BEF', lineWidth: 1.5, lineStyle: 'dashed', priceLineVisible: false, lastValueVisible: false } },
    ],

    calc(bars, settings, store) {
      const times = bars.map((b) => b.time)
      const days = store?.held ? [...store.held.days.values()] : []
      const { call, put } = foldBars(times, days, store?.span)
      if (store) store.view = { times, call, put, closes: bars.map((b) => b.close), callColor: settings.callColor, putColor: settings.putColor, price: settings.price !== false }
      return { call, put, price: bars.map((b) => (settings.price === false ? null : b.close)) }
    },

    attach(ctx) {
      const store = ctx.store
      let cancelled = false
      let point = null

      async function load(held, c, minutes, first, last, live) {
        held.busy = true
        try {
          const query = new URLSearchParams({
            underlying: c.underlying, from: isoOfDay(first), to: isoOfDay(last), expiries: c.ranks.join(','), strikes: c.strikes, calls: c.calls.join(','), puts: c.puts.join(','), minutes,
          })
          const r = await fetch(`/writerflow/api/oichange?${query}`, { credentials: 'same-origin', headers: { Accept: 'application/json' } })
          const j = await r.json()
          if (j.status !== 'success') throw new Error(j.message)
          for (const d of j.data.days) held.days.set(d.date, d)
          if (!live) {
            // An empty stretch further back is where the kept days begin.
            if (held.from != null && !j.data.days.length) held.done = true
            held.from = first
          }
          held.error = null
        } catch (e) {
          held.error = e instanceof TypeError || !e?.message ? 'OI Change could not be loaded. It is tried again in 30 seconds.' : e.message
          held.retryAt = Date.now() / 1000 + REFRESH_S
        } finally {
          held.busy = false
        }
        if (cancelled || store.held !== held) return
        ctx.setDataStatus?.(held.error ? { state: 'error', error: new Error(held.error) } : { state: held.days.size ? 'ready' : 'empty' })
        ctx.requestRecompute()
        sync()
      }

      function sync() {
        const bars = ctx.bars()
        if (cancelled || !bars?.length) return
        const c = cfg(ctx.settings(), ctx.symbol?.())
        if (!c.underlying) return
        const minutes = Math.min(1440, Math.max(1, Math.floor(intervalSeconds(ctx.interval?.()) / 60)))
        const seconds = intervalSeconds(ctx.interval?.())
        store.span = seconds < DAY_S ? seconds : Infinity
        const sig = JSON.stringify([c, minutes])
        if (store.sig !== sig) {
          store.sig = sig
          store.held = { days: new Map(), from: null, done: false, busy: false, error: null, retryAt: 0, lastLive: 0 }
          ctx.requestRecompute()
        }
        const held = store.held
        const now = Date.now() / 1000
        if (held.busy || now < held.retryAt) return
        const today = dayOf(now)
        const ask = nextDays(held, dayOf(bars[0].time), today, c.most)
        if (ask) {
          held.lastLive = now
          load(held, c, minutes, ask[0], ask[1], false)
          return
        }
        if (document.hidden || now - held.lastLive < REFRESH_S) return
        const ist = new Date((now + IST) * 1000)
        const hm = ist.getUTCHours() * 100 + ist.getUTCMinutes()
        if (ist.getUTCDay() % 6 === 0 || hm < 915 || hm > 1547) return
        held.lastLive = now
        load(held, c, minutes, today, today, true)
      }
      sync()
      const timer = setInterval(sync, 2000)
      // A new minute was recorded: read it now instead of at the next beat.
      const stopHearing =
        typeof onServerEvent === 'function'
          ? onServerEvent('writer_flow_update', (data) => {
              if (cancelled || document.hidden || !store.held || data?.underlying !== cfg(ctx.settings(), ctx.symbol?.()).underlying) return
              store.held.lastLive = 0
              sync()
            })
          : null

      const layer = {
        zOrder: () => 'normal',
        draw(c, rc) {
          const v = store.view
          if (!v?.times.length) return
          const dpr = rc.dpr || 1
          const { xOf, from, to } = onScreen(rc, v.times)
          const spacing = rc.timeScale.barSpacing
          const wide = Math.max(1, Math.round(spacing * 0.36 * dpr))
          const zero = Math.round(rc.priceScale.priceToY(0) * dpr)
          c.save()
          // The price axis is on the same canvas: a bar at the edge must stop there.
          c.beginPath()
          c.rect(0, 0, rc.plotWidth * dpr, rc.plotHeight * dpr)
          c.clip()
          for (const [values, color, side] of [[v.call, v.callColor, -1], [v.put, v.putColor, 0]]) {
            c.fillStyle = color
            for (let i = from; i <= to; i++) {
              if (!values[i]) continue
              const x = Math.round(xOf(i) * dpr) + side * wide
              const y = Math.round(rc.priceScale.priceToY(values[i]) * dpr)
              c.fillRect(x, Math.min(y, zero), wide, Math.max(1, Math.abs(y - zero)))
            }
          }
          c.restore()
        },
      }
      const words = {
        zOrder: () => 'top',
        hitTest(x, y, rc) {
          const v = store.view
          if (!v?.times.length) return null
          const best = barAt(rc, v, x)
          if (best < 0) return null
          point = { x, y }
          return { externalId: `${HOVER_ID}${best}`, zOrder: 'top', distance: 0 }
        },
        draw(c, rc) {
          const v = store.view
          const held = store.held
          if (!v || !held) return
          const dpr = rc.dpr || 1
          const dates = [...held.days.keys()].sort()
          const id = typeof rc.hoverId === 'string' ? rc.hoverId : ''
          // Looked up again here: a chart still zooming has moved since the pointer was tested.
          const i = id.startsWith(HOVER_ID) && point ? barAt(rc, v, point.x) : -1
          // The dates belong to the day under the pointer, else to the newest one.
          const day = i >= 0 && v.times[i] != null ? isoOfDay(dayOf(v.times[i])) : null
          const newest = held.days.get(day) || held.days.get(dates[dates.length - 1])
          const s = cfg(ctx.settings(), ctx.symbol?.())
          const strikes = s.calls.length || s.puts.length ? 'custom strikes' : s.strikes === '0' ? 'all strikes' : `ATM ±${s.strikes} strikes`
          const text = held.error || (newest ? `${s.underlying}  ${newest.expiries.map(shortDate).join(', ')}  ${strikes}` : held.busy ? 'Loading open interest' : `No open interest is kept for ${s.underlying} here.`)
          c.save()
          c.font = `${10 * dpr}px sans-serif`
          c.fillStyle = rc.theme?.axisText || '#d1d4dc'
          c.globalAlpha = 0.75
          c.textBaseline = 'top'
          c.fillText(text, 8 * dpr, 26 * dpr)
          c.restore()
          if (i < 0 || v.call[i] == null) return
          const at = new Date((v.times[i] + IST) * 1000)
          const clock = at.toLocaleTimeString('en-US', { hour: '2-digit', minute: '2-digit', timeZone: 'UTC' })
          const past = i > 0 ? v.closes.slice(0, i).findLastIndex((_, k) => dayOf(v.times[k]) < dayOf(v.times[i])) : -1
          const moved = past >= 0 ? ((v.closes[i] / v.closes[past] - 1) * 100).toFixed(2) : null
          drawBox(c, rc, point.x, point.y, [
            { name: intervalSeconds(ctx.interval?.()) >= DAY_S ? shortDate(day) : `${shortDate(day)}, ${clock}` },
            { name: 'Call OI Chg', value: formatQty(v.call[i]), color: v.callColor },
            { name: 'Put OI Chg', value: formatQty(v.put[i]), color: v.putColor },
            ...(v.price ? [{ name: String(ctx.symbol?.() || 'Price'), value: `${v.closes[i].toFixed(2)}${moved == null ? '' : `  ${moved > 0 ? '+' : ''}${moved}%`}`, color: '#CF4BEF', dash: true }] : []),
          ])
        },
      }
      ctx.addPrimitive?.(layer)
      ctx.addPrimitive?.(words)
      return () => {
        cancelled = true
        clearInterval(timer)
        stopHearing?.()
        ctx.removePrimitive?.(layer)
        ctx.removePrimitive?.(words)
      }
    },
  })
}
