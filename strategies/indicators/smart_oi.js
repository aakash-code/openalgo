/**
 * Smart OI.
 *
 * A pane under the chart with the day's option positioning over a fixed
 * window of strikes, read from the Writer Flow record:
 *
 * - Call OI change and Put OI change since the previous session's official
 *   close, summed over the window (lines).
 * - Put minus call (PE-CE), the same two netted (line).
 * - Smart OI: each bar's change in PE-CE (bars). Green: puts added faster
 *   than calls, or calls cut faster; red the reverse.
 * - Volume put-call ratio for the day so far (its own scale).
 *
 * The window is the strike nearest the latest price and Strikes either side,
 * fixed for the whole day so a strike never enters or leaves the totals as the
 * price moves. On any timeframe a bar takes the last minute inside it for the
 * open interest, the sum of its minutes for volume, and Smart OI is the
 * change from the previous bar's last minute.
 *
 * Hover anywhere in the pane for that bar's numbers.
 *
 * Checked against StockMojo's Smart OI on 1-Dec-2026 (NIFTY, range 15): the
 * previous close agreed exactly, and the minute totals to within 0.1%.
 */

const UPDATE_EVENT = 'writer_flow_update'
const REFRESH_MS = 30000
// The minute in progress, from the server's live option book: no broker call.
const LIVE_MS = 2000
const HOVER_ID = 'smart-oi-bar:'
const CALL_COLOR = '#F23645'
const PUT_COLOR = '#22AB94'
const NET_COLOR = '#7E57C2'
const PCR_COLOR = '#FF9800'
const DOWN_BAR = 'rgba(242,54,69,0.55)'
const UP_BAR = 'rgba(34,171,148,0.55)'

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

const strikesOf = (settings) => Math.max(1, Math.min(40, Math.round(Number(settings.strikes) || 15)))

/** Quantity in lakh, or crore from 100 lakh; lots as they are. */
function formatQty(value, unit, signed = true) {
  if (value == null || !Number.isFinite(value)) return '-'
  const sign = signed && value > 0 ? '+' : value < 0 ? '-' : ''
  const n = Math.abs(value)
  if (unit === 'lots') return `${sign}${Math.round(n).toLocaleString('en-IN')} lots`
  if (n >= 1e7) return `${sign}${(n / 1e7).toFixed(2)}Cr`
  return `${sign}${(n / 1e5).toFixed(2)}L`
}

function hhmm(t) {
  const d = new Date((t + 19800) * 1000)
  return `${String(d.getUTCHours()).padStart(2, '0')}:${String(d.getUTCMinutes()).padStart(2, '0')}`
}

/**
 * The day's recorded minutes with the live minute in progress appended, when
 * the live answer is newer than the last recorded one. Pure.
 */
export function withLive(body, live) {
  if (!body || body.status !== 'success' || !live || live.status !== 'success') return body
  const last = body.epochs?.length ? body.epochs[body.epochs.length - 1] : -Infinity
  if (!(live.epoch > last)) return body
  const out = { ...body, live_epoch: live.epoch, live_age: live.age }
  for (const k of ['epochs', 'call_oi', 'put_oi', 'call_chg', 'put_chg', 'call_vol', 'put_vol', 'held']) {
    out[k] = [...(body[k] || []), k === 'epochs' ? live.epoch : live[k]]
  }
  return out
}

/**
 * The minutes folded onto the chart's bars. A minute labelled t belongs to the
 * bar whose time is the last one at or before t. Returns per-bar arrays, null
 * where the bar holds no recorded minute. Pure.
 *
 * Nothing partial is ever shown. A minute counts only when every contract of
 * the window was recorded by then (held == contracts); otherwise its total is
 * missing a strike and would be a wrong number, not a rough one:
 * - open interest and PE-CE come from the bar's last minute, and are null
 *   when that minute is incomplete;
 * - Smart OI needs this bar and the one before it complete;
 * - a bar's volume needs every minute in it complete;
 * - the volume PCR is a sum since the open, so it stops at the first
 *   incomplete minute and stays blank for the rest of the day.
 * `partial[b]` says a bar was left blank for that reason.
 */
export function foldBars(barTimes, body) {
  const n = barTimes.length
  const col = () => new Array(n).fill(null)
  const out = {
    call: col(), put: col(), net: col(), smart: col(), callVol: col(), putVol: col(),
    volPcr: col(), callOi: col(), putOi: col(), held: col(), first: col(), last: col(),
    partial: new Array(n).fill(false),
  }
  const ep = body?.epochs
  if (!Array.isArray(ep) || !ep.length || !n) return out
  const need = Number(body.contracts) || 0
  const complete = (k) => need > 0 && Number(body.held?.[k]) >= need
  let b = 0
  let sumCallVol = 0
  let sumPutVol = 0
  let volValid = true
  // The open is the previous close, where put minus call is 0 by definition.
  let prevNet = 0
  let lastBar = -1
  let barVolValid = true
  for (let k = 0; k < ep.length; k++) {
    const t = ep[k]
    if (t < barTimes[0]) continue
    while (b + 1 < n && barTimes[b + 1] <= t) b++
    if (b !== lastBar) {
      if (lastBar >= 0) prevNet = out.net[lastBar]
      lastBar = b
      barVolValid = true
      out.first[b] = t
    }
    const ok = complete(k)
    out.last[b] = t
    out.held[b] = body.held[k]
    out.partial[b] = !ok
    if (!ok) {
      volValid = false
      barVolValid = false
      for (const key of ['call', 'put', 'net', 'smart', 'callOi', 'putOi', 'callVol', 'putVol', 'volPcr']) out[key][b] = null
      continue
    }
    const net = body.put_chg[k] - body.call_chg[k]
    out.call[b] = body.call_chg[k]
    out.put[b] = body.put_chg[k]
    out.net[b] = net
    out.smart[b] = prevNet == null ? null : net - prevNet
    out.callOi[b] = body.call_oi[k]
    out.putOi[b] = body.put_oi[k]
    sumCallVol += body.call_vol[k] || 0
    sumPutVol += body.put_vol[k] || 0
    if (barVolValid) {
      out.callVol[b] = (out.callVol[b] || 0) + (body.call_vol[k] || 0)
      out.putVol[b] = (out.putVol[b] || 0) + (body.put_vol[k] || 0)
    }
    out.volPcr[b] = volValid && sumCallVol > 0 ? sumPutVol / sumCallVol : null
  }
  return out
}

function drawTip(c, rc, x, y, lines) {
  const dpr = rc.dpr || 1
  const tight = lines.length * 15 + 8 > rc.plotHeight - 8
  const fontPx = tight ? 9 : 11
  const lineGap = tight ? 1 : 4
  const pad = tight ? 3 : 6
  c.save()
  c.font = `${fontPx * dpr}px sans-serif`
  const w = Math.max(...lines.map((l) => c.measureText(l.text).width / dpr)) + pad * 2
  const h = lines.length * (fontPx + lineGap) + pad * 2 - lineGap
  let left = x + 14
  if (left + w > rc.plotWidth - 4) left = x - 14 - w
  left = Math.max(4, left)
  const top = Math.max(4, Math.min(rc.plotHeight - h - 4, y - h / 2))
  c.globalAlpha = 1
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

export default function ({ registerIndicator, onServerEvent }) {
  registerIndicator({
    id: 'smart-oi',
    name: 'Smart OI',
    category: 'Custom',
    placement: 'pane',
    noTimeframe: true,

    inputs: [
      {
        key: 'underlying', type: 'text', label: 'Underlying', default: '', group: 'Instrument',
        tooltip: "Left blank, the chart's own symbol is used: NIFTY futures read NIFTY.",
      },
      {
        key: 'strikes', type: 'number', label: 'Strikes Either Side Of ATM', default: 15, min: 1, max: 40, step: 1, group: 'Instrument',
        tooltip: 'The window is the strike nearest the latest price and this many either side, fixed for the day. Only strikes the Writer Flow recorder holds can count (OI_FLOW_STRIKES_AROUND_ATM).',
      },
      { key: 'showNet', type: 'boolean', label: 'Put Minus Call Line', default: true, group: 'Display' },
      { key: 'showSmart', type: 'boolean', label: 'Smart OI Bars', default: true, group: 'Display' },
      { key: 'showPcr', type: 'boolean', label: 'Volume PCR Line', default: true, group: 'Display' },
    ],

    plots: [
      { key: 'smart', type: 'histogram', title: 'Smart OI (bar change in PE-CE)', priceScaleId: 'overlay:smart-oi-bars', style: { color: UP_BAR, base: 0 }, colorBy: ({ value }) => (value >= 0 ? UP_BAR : DOWN_BAR) },
      { key: 'put', type: 'line', title: 'Put OI change', style: { color: PUT_COLOR, lineWidth: 2, priceLineVisible: false } },
      { key: 'call', type: 'line', title: 'Call OI change', style: { color: CALL_COLOR, lineWidth: 2, priceLineVisible: false } },
      { key: 'net', type: 'line', title: 'PE-CE', style: { color: NET_COLOR, lineWidth: 2, priceLineVisible: false } },
      { key: 'pcr', type: 'line', title: 'Volume PCR', priceScaleId: 'overlay:smart-oi-pcr', style: { color: PCR_COLOR, lineWidth: 1, priceLineVisible: false } },
    ],

    calc(bars, settings, store) {
      const n = bars.length
      const empty = () => new Array(n).fill(null)
      const body = withLive(store?.smartOi, store?.smartOiLive)
      if (!body || body.status !== 'success') {
        if (store) store.hover = null
        return { smart: empty(), put: empty(), call: empty(), net: empty(), pcr: empty() }
      }
      const times = bars.map((b) => b.time)
      const f = foldBars(times, body)
      // Lakh quantity on NSE and BSE; lots, as MCX quotes them, on MCX.
      const scale = body.oi_unit === 'lots' ? 1 : 1e5
      const s = (arr) => arr.map((v) => (v == null ? null : v / scale))
      if (store) store.hover = { times, f, body }
      return {
        smart: settings.showSmart === false ? empty() : s(f.smart),
        put: s(f.put),
        call: s(f.call),
        net: settings.showNet === false ? empty() : s(f.net),
        pcr: settings.showPcr === false ? empty() : f.volPcr,
      }
    },

    attach(ctx) {
      const store = ctx.store
      let cancelled = false
      let timer = null
      let asked = ''
      let point = null

      const run = async () => {
        if (cancelled) return
        const settings = ctx.settings()
        const underlying = resolveUnderlying(settings, ctx.symbol?.())
        if (!underlying) return
        const key = `${underlying}|${strikesOf(settings)}`
        asked = key
        try {
          const res = await fetch(
            `/writerflow/api/smartoi?underlying=${encodeURIComponent(underlying)}&strikes=${strikesOf(settings)}`,
            { credentials: 'same-origin' },
          )
          const body = await res.json().catch(() => null)
          if (cancelled || asked !== key) return
          store.smartOi = body
          ctx.requestRecompute()
        } catch {
          // A failed refresh keeps the last answer; the next beat tries again.
        }
      }
      // The minute in progress, every LIVE_MS while the tab is in front.
      const live = setInterval(async () => {
        if (cancelled || document.hidden || !asked) return
        const [underlying, strikes] = asked.split('|')
        try {
          const res = await fetch(
            `/writerflow/api/smartoi/live?underlying=${encodeURIComponent(underlying)}&strikes=${strikes}`,
            { credentials: 'same-origin' },
          )
          const data = await res.json().catch(() => null)
          if (cancelled || !data) return
          store.smartOiLive = data.status === 'success' ? data : null
          ctx.requestRecompute()
        } catch {
          // The next tick tries again; the recorded minutes stay drawn.
        }
      }, LIVE_MS)
      const beat = () => {
        if (!cancelled && !document.hidden) run()
        timer = setTimeout(beat, REFRESH_MS)
      }
      const keyNow = () => {
        const s = ctx.settings()
        return `${resolveUnderlying(s, ctx.symbol?.())}|${strikesOf(s)}`
      }
      let lastKey = keyNow()
      beat()
      // A new symbol or window is fetched at once, not at the next beat.
      const watch = setInterval(() => {
        const k = keyNow()
        if (k !== lastKey) {
          lastKey = k
          run()
        }
      }, 1000)
      const stopHearing =
        typeof onServerEvent === 'function'
          ? onServerEvent(UPDATE_EVENT, (data) => {
              if (cancelled || document.hidden) return
              if (data && data.underlying && data.underlying !== asked.split('|')[0]) return
              run()
            })
          : null

      const tip = {
        zOrder() {
          return 'top'
        },
        hitTest(x, y, rc) {
          const h = store.hover
          if (!h) return null
          const i = barAt(rc, h.times, x)
          if (i < 0 || h.f.last[i] == null) return null
          point = { x, y }
          return { externalId: `${HOVER_ID}${i}`, zOrder: 'top', distance: 0 }
        },
        draw(c, rc) {
          const id = typeof rc.hoverId === 'string' ? rc.hoverId : ''
          const h = store.hover
          if (!id.startsWith(HOVER_ID) || !h || !point) return
          const i = Number(id.slice(HOVER_ID.length))
          const f = h.f
          const b = h.body
          if (f.last[i] == null) return
          const u = b.oi_unit
          const span0 = f.first[i] === f.last[i] ? hhmm(f.first[i]) : `${hhmm(f.first[i])}-${hhmm(f.last[i])}`
          // The minute in progress says so, and how old its oldest tick is.
          const forming = b.live_epoch != null && f.last[i] === b.live_epoch
          const span = forming ? `${span0} live, ${b.live_age}s` : span0
          if (f.partial[i]) {
            drawTip(c, rc, point.x, point.y, [
              { text: `${b.underlying} ${b.expiry}  ${hhmm(f.last[i])}` },
              { text: `Not shown: ${f.held[i]} of ${b.contracts} contracts of ${b.strikes[0]}-${b.strikes[b.strikes.length - 1]} were recorded by then.` },
              { text: 'A total missing a strike would be wrong, so this bar is left blank.' },
            ])
            return
          }
          const from = b.anchor === 'official close' ? `${b.from} close` : b.anchor === 'last reading' ? `${b.from} last reading` : 'today\'s open'
          // Six short lines, so the box fits a pane only a hundred pixels tall.
          const lines = [
            { text: `${b.underlying} ${b.expiry}  ${span}` },
            { text: `Call OI ${formatQty(f.call[i], u)}   Put OI ${formatQty(f.put[i], u)}` },
            { text: `PE-CE ${formatQty(f.net[i], u)}   Smart OI ${formatQty(f.smart[i], u)}`, color: f.smart[i] >= 0 ? PUT_COLOR : CALL_COLOR },
            {
              text: `Volume ${f.callVol[i] == null ? 'not complete this bar' : `C ${formatQty(f.callVol[i], u, false)}  P ${formatQty(f.putVol[i], u, false)}`}   Vol PCR ${f.volPcr[i] == null ? 'not complete today' : f.volPcr[i].toFixed(3)}`,
              color: PCR_COLOR,
            },
            { text: `OI now C ${formatQty(f.callOi[i], u, false)}  P ${formatQty(f.putOi[i], u, false)}` },
            { text: `${b.strikes[0]}-${b.strikes[b.strikes.length - 1]}, change from ${from}` },
          ]
          drawTip(c, rc, point.x, point.y, lines)
        },
      }
      if (typeof ctx.addPrimitive === 'function') ctx.addPrimitive(tip)

      return () => {
        cancelled = true
        clearTimeout(timer)
        clearInterval(live)
        clearInterval(watch)
        stopHearing?.()
        if (typeof ctx.removePrimitive === 'function') ctx.removePrimitive(tip)
      }
    },
  })
}
