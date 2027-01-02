/**
 * ATM Straddle VWAP Re-Entry. Ported from the Pine study
 * "ATM Straddle VWAP Re-Entry-mvl".
 *
 * Add it to a NIFTY (index or futures) chart, 1 minute recommended.
 *  - From the first entry time, sell the ATM straddle only while the straddle is
 *    below its VWAP (call day-VWAP plus put day-VWAP of that strike, from 09:15).
 *  - Exit when the straddle closes above its VWAP continuously for N minutes.
 *  - Re-enter a fresh ATM straddle when it is below its VWAP again.
 *  - Square off at the square-off time; done for the day.
 *
 * The option bars come from the terminal's own feed (the same broker session
 * the chart uses). Expiry left blank means the nearest listed expiry on or
 * after each day; on an earlier day, whose contracts are no longer listed, the
 * underlying's own expiry weekday (see ruleExpiry).
 */
// ------------------------------------------------------------------ expiries
// Dates as day numbers (days since 1970 in India). The expiries listed now, by exchange and
// root: the exchange moves one before a holiday (NIFTY's of 26-Jan-2027 is on the 25th),
// which no weekday rule knows. Asked for once a day; a failure is asked again in a minute.
const MONTH = ['JAN', 'FEB', 'MAR', 'APR', 'MAY', 'JUN', 'JUL', 'AUG', 'SEP', 'OCT', 'NOV', 'DEC']
const LISTED = new Map()
const ASKING = new Set()
const dayOf = (t) => Math.floor((t + 19800) / 86400)

/**
 * The expiry of a session among those listed today. An expired one is no longer listed, so
 * for an earlier day whose weekday expiry has passed `rule`, that weekday's date, stands.
 */
export function expiryOf(day, today, rule, listed) {
  const next = listed.find((e) => e >= day)
  if (next == null) return rule
  return next <= rule || rule > today || day === today ? next : rule
}

/**
 * The date an expiry falls on by the exchange's rule, on or after `day`: Tuesday on NSE and
 * Thursday on BSE, weekly for NIFTY and SENSEX and the month's last one for every other name.
 * True since September 2025; a holiday moves one earlier, which only the listed dates know.
 */
export function ruleExpiry(day, exchange, root) {
  // Day 0 is Thursday 1-Jan-1970, and Sunday is weekday 0.
  const weekday = exchange === 'BFO' ? 4 : 2
  let at = day + ((weekday - ((day + 4) % 7) + 7) % 7)
  if (root === 'NIFTY' || root === 'SENSEX') return at
  const month = (d) => new Date(d * 864e5).getUTCMonth()
  while (month(at + 7) === month(at)) at += 7
  return at
}

const listedFor = (exchange, root) => LISTED.get(`${exchange}|${root}`)?.days ?? []

/** Whether the listed expiries are known, or known to be out of reach; asks for them if not. */
function expiriesKnown(exchange, root, whenRead) {
  const key = `${exchange}|${root}`
  const now = Date.now() / 1000
  const held = LISTED.get(key)
  if ((!held || now >= held.until) && !ASKING.has(key)) {
    ASKING.add(key)
    fetch(`/search/api/expiries?${new URLSearchParams({ exchange, underlying: root, instrumenttype: 'options' })}`, { credentials: 'same-origin' })
      .then((reply) => reply.json())
      .then((body) => {
        const days = body.expiries.map((text) => {
          const [d, mon, y] = text.split('-')
          return Date.UTC(2000 + Number(y), MONTH.indexOf(mon), Number(d)) / 864e5
        })
        LISTED.set(key, { days: days.sort((a, b) => a - b), until: (dayOf(now) + 1) * 86400 - 19800 })
      })
      .catch(() => LISTED.set(key, { days: held?.days ?? [], until: now + 60 }))
      .finally(() => {
        ASKING.delete(key)
        whenRead()
      })
  }
  return held != null
}

export default function ({ registerIndicator, utcSecondsToZonedParts, zonedDayIndex, IndicatorInputError }) {
  const ZONE = 'Asia/Kolkata'

  const int = (v, d, lo) => {
    const n = Math.floor(Number(v))
    return Number.isFinite(n) && n >= lo ? n : d
  }
  const hhmm = (v, d) => {
    const m = /^(\d{1,2}):(\d{2})$/.exec(String(v ?? '').trim())
    return m ? Number(m[1]) * 60 + Number(m[2]) : d
  }
  const minuteOf = (t) => {
    const p = utcSecondsToZonedParts(t, ZONE)
    return p.hour * 60 + p.minute
  }

  function stepOf(bars) {
    let best = Infinity
    for (let i = Math.max(1, bars.length - 50); i < bars.length; i++) {
      const d = bars[i].time - bars[i - 1].time
      if (d > 0 && d < best) best = d
    }
    return Number.isFinite(best) ? best : 60
  }

  function expiryFor(dayIdx, settings) {
    const typed = String(settings.expiry ?? '').trim().toUpperCase()
    if (/^\d{2}[A-Z]{3}\d{2}$/.test(typed)) return typed
    const { exchange, root } = contractsOf(settings)
    const d = new Date(expiryOf(dayIdx, dayOf(Date.now() / 1000), ruleExpiry(dayIdx, exchange, root), listedFor(exchange, root)) * 864e5)
    return String(d.getUTCDate()).padStart(2, '0') + MONTH[d.getUTCMonth()] + String(d.getUTCFullYear()).slice(2)
  }

  const contractsOf = (settings) => ({
    root: String(settings.underlying || 'NIFTY').trim().toUpperCase(),
    exchange: String(settings.optionExchange || 'NFO').trim().toUpperCase(),
  })

  // Days (zoned day index) in the run window, with each day's bars.
  function daysOf(bars, settings) {
    const back = int(settings.daysBack, 1, 1)
    const days = new Map()
    for (let i = 0; i < bars.length; i++) {
      const d = zonedDayIndex(bars[i].time, ZONE)
      if (!days.has(d)) days.set(d, [])
      days.get(d).push(i)
    }
    const keys = [...days.keys()].sort((a, b) => a - b).slice(-back)
    return keys.map((d) => ({ day: d, idx: days.get(d) }))
  }

  function atm(spot, gap) {
    return Math.round(spot / gap) * gap
  }

  // The underlying's own price at a time. The chart may show something else
  // (a spread, a future, an option), so ATM never comes from the chart's bars.
  function spotAt(store, day, t) {
    const rows = store.spot?.get(day)
    if (!rows?.length || rows[0].time > t) return null
    let lo = 0
    let hi = rows.length - 1
    while (lo < hi) {
      const mid = (lo + hi + 1) >> 1
      if (rows[mid].time <= t) lo = mid
      else hi = mid - 1
    }
    return rows[lo].close
  }

  function underlyingExchange(settings) {
    const root = String(settings.underlying || 'NIFTY').trim().toUpperCase()
    return root === 'SENSEX' || root === 'BANKEX' ? 'BSE_INDEX' : 'NSE_INDEX'
  }

  // Strikes a day can need: every ATM the underlying touched, plus one either side.
  function strikesFor(rows, gap) {
    let lo = Infinity
    let hi = -Infinity
    for (const r of rows) {
      lo = Math.min(lo, r.low)
      hi = Math.max(hi, r.high)
    }
    if (!Number.isFinite(lo)) return []
    const out = []
    for (let k = atm(lo, gap) - gap; k <= atm(hi, gap) + gap; k += gap) out.push(k)
    return out
  }

  function symbolOf(settings, exp, strike, side) {
    const root = String(settings.underlying || 'NIFTY').trim().toUpperCase()
    return `${root}${exp}${strike}${side}`
  }

  function compute(bars, settings, store) {
    const n = bars.length
    const out = {
      below: new Array(n).fill(null),
      above: new Array(n).fill(null),
      vwap: new Array(n).fill(null),
      entry: new Array(n).fill(null),
    }
    const events = []
    const inPos = new Array(n).fill(false)
    const status = { text: 'WAIT', strike: null, straddle: null, vwap: null, entry: null, openPts: 0, dayPts: 0, trades: 0, symbol: '-' }
    if (!n) return { out, events, inPos, status }
    const gap = int(settings.strikeGap, 50, 1)
    const startM = hhmm(settings.startTime, 9 * 60 + 20)
    const sqM = hhmm(settings.squareOffTime, 15 * 60 + 30)
    const cutM = hhmm(settings.cutoffTime, 15 * 60)
    const exitSec = int(settings.exitMinutes, 10, 1) * 60
    const step = stepOf(bars)
    const legs = store.legs ?? new Map()
    const days = daysOf(bars, settings)
    const lastDay = days.length ? days[days.length - 1].day : null

    for (const { day, idx } of days) {
      const exp = expiryFor(day, settings)
      let state = 0
      let posStrike = null
      let entryPx = null
      let aboveSince = null
      let dayPts = 0
      let trades = 0
      // Cumulative VWAP per option symbol for the day.
      const vw = new Map()
      const legAt = (sym, t) => {
        const series = legs.get(`${day}|${sym}`)
        if (!series) return null
        let acc = vw.get(sym)
        if (!acc) {
          acc = { k: 0, pv: 0, v: 0, last: null }
          vw.set(sym, acc)
        }
        while (acc.k < series.length && series[acc.k].time <= t) {
          const b = series[acc.k++]
          const w = Number.isFinite(b.volume) && b.volume > 0 ? b.volume : 1
          acc.pv += ((b.high + b.low + b.close) / 3) * w
          acc.v += w
          acc.last = b.close
        }
        return acc.last == null || acc.v === 0 ? null : { close: acc.last, vwap: acc.pv / acc.v }
      }
      for (let p = 0; p < idx.length; p++) {
        const i = idx[p]
        const t = bars[i].time
        const tcM = minuteOf(t + step)
        const inSession = tcM >= startM && tcM <= sqM
        const lastOfDay = p === idx.length - 1 && day !== lastDay
        const isSq = tcM >= sqM || lastOfDay
        const entryOK = !settings.useCutoff || tcM <= cutM
        const spot = spotAt(store, day, t)
        const reqStrike = state === 1 ? posStrike : spot == null ? null : atm(spot, gap)
        let straddle = null
        let sVwap = null
        if (inSession && reqStrike != null) {
          const ce = legAt(symbolOf(settings, exp, reqStrike, 'CE'), t)
          const pe = legAt(symbolOf(settings, exp, reqStrike, 'PE'), t)
          if (ce && pe) {
            straddle = ce.close + pe.close
            sVwap = ce.vwap + pe.vwap
          }
        }
        const ok = straddle != null && sVwap != null
        if (state === 1) {
          if (ok) aboveSince = straddle > sVwap ? (aboveSince ?? t) : null
          const timeExit = aboveSince != null && t + step - aboveSince >= exitSec
          if (isSq || timeExit) {
            const xPx = straddle ?? entryPx
            const pts = entryPx - xPx
            dayPts += pts
            events.push({ i, kind: isSq ? 'sq' : 'exit', price: xPx, strike: posStrike, pts })
            state = isSq ? 2 : 0
            posStrike = null
            entryPx = null
            aboveSince = null
          }
        } else if (state === 0 && ok && tcM >= startM && !isSq && entryOK && straddle < sVwap) {
          state = 1
          posStrike = reqStrike
          entryPx = straddle
          aboveSince = null
          trades += 1
          events.push({ i, kind: 'entry', price: straddle, strike: reqStrike, vwap: sVwap, n: trades })
        }
        if (ok) {
          out.vwap[i] = sVwap
          if (straddle < sVwap) out.below[i] = straddle
          else out.above[i] = straddle
        }
        inPos[i] = state === 1
        if (state === 1) out.entry[i] = entryPx
        if (day === lastDay && p === idx.length - 1) {
          const openPts = state === 1 && straddle != null ? entryPx - straddle : 0
          status.text = state === 1 ? 'SHORT STRADDLE' : state === 2 ? 'DONE' : tcM < startM ? 'BEFORE ENTRY TIME' : 'WAIT (needs below VWAP)'
          status.strike = reqStrike
          status.straddle = straddle
          status.vwap = sVwap
          status.entry = state === 1 ? entryPx : null
          status.openPts = openPts
          status.dayPts = dayPts + openPts
          status.trades = trades
          status.symbol = inSession ? symbolOf(settings, exp, reqStrike, 'CE') + ' / PE' : '-'
        }
      }
    }
    // Join the two coloured halves so the line has no hole at a flip.
    const b0 = out.below.slice()
    const a0 = out.above.slice()
    for (let i = 1; i < n; i++) {
      if (b0[i] != null && a0[i - 1] != null) out.above[i] = b0[i]
      if (a0[i] != null && b0[i - 1] != null) out.below[i] = a0[i]
    }
    return { out, events, inPos, status }
  }

  const last = new WeakMap()
  const run = (bars, settings, store) => {
    const key = JSON.stringify(settings) + '|' + (store.rev ?? 0)
    const hit = last.get(bars)
    if (hit && hit.key === key && hit.n === bars.length && hit.c === bars[bars.length - 1]?.close) return hit.r
    const r = compute(bars, settings, store)
    last.set(bars, { key, n: bars.length, c: bars[bars.length - 1]?.close, r })
    return r
  }
  // The hooks are not handed the store, so they read what calc last worked out
  // for these bars (calc always runs first, on the same bars).
  const seen = (bars, settings) => last.get(bars)?.r ?? compute(bars, settings, {})
  const fmt = (v) => (v == null || !Number.isFinite(v) ? '-' : v.toFixed(2))

  registerIndicator({
    id: 'mvl-atm-straddle-vwap',
    name: 'ATM Straddle VWAP Re-Entry',
    category: 'Custom',
    placement: 'pane',
    inputs: [
      { key: 'underlying', type: 'text', label: 'Underlying', default: 'NIFTY', group: 'Straddle setup' },
      { key: 'optionExchange', type: 'text', label: 'Option exchange', default: 'NFO', group: 'Straddle setup' },
      { key: 'expiry', type: 'text', label: 'Expiry (DDMMMYY, blank = nearest)', default: '', group: 'Straddle setup' },
      { key: 'strikeGap', type: 'number', label: 'Strike interval', default: 50, min: 1, group: 'Straddle setup' },
      { key: 'lotSize', type: 'number', label: 'Lot size', default: 65, min: 1, group: 'Straddle setup' },
      { key: 'lots', type: 'number', label: 'Lots', default: 1, min: 1, group: 'Straddle setup' },
      { key: 'startTime', type: 'text', label: 'First entry (HH:MM)', default: '09:20', group: 'Timing' },
      { key: 'squareOffTime', type: 'text', label: 'Square-off (HH:MM)', default: '15:30', group: 'Timing' },
      { key: 'exitMinutes', type: 'number', label: 'Exit after N minutes above VWAP', default: 10, min: 1, group: 'Timing' },
      { key: 'useCutoff', type: 'boolean', label: 'No fresh entry after the cutoff', default: false, group: 'Timing' },
      { key: 'cutoffTime', type: 'text', label: 'Cutoff (HH:MM)', default: '15:00', group: 'Timing' },
      { key: 'daysBack', type: 'number', label: 'Run on the last N trading days', default: 1, min: 1, max: 5, group: 'Timing' },
      { key: 'showLabels', type: 'boolean', label: 'Entry / exit labels', default: true, group: 'Display' },
      { key: 'showBg', type: 'boolean', label: 'Shade in-position bars', default: true, group: 'Display' },
      { key: 'showTable', type: 'boolean', label: 'Status table', default: true, group: 'Display' },
    ],
    plots: [
      { key: 'below', type: 'line', title: 'Straddle (below VWAP)', style: { color: '#00e676', lineWidth: 2 } },
      { key: 'above', type: 'line', title: 'Straddle (above VWAP)', style: { color: '#ff5252', lineWidth: 2 } },
      { key: 'vwap', type: 'line', title: 'Straddle VWAP', style: { color: '#ff9800', lineWidth: 2 } },
      { key: 'entry', type: 'line', title: 'Entry price', style: { color: '#00bcd4', lineWidth: 1 } },
    ],

    // Fetches the call and put bars of every strike the day needs, and refreshes
    // the latest day every 20 seconds so the live straddle keeps moving.
    attach(ctx) {
      if (!ctx.requestBars) return undefined
      let stopped = false
      const store = ctx.store
      store.legs = store.legs ?? new Map()
      store.spot = store.spot ?? new Map()
      store.rev = store.rev ?? 0
      // key -> { at: last request (s), fails: refusals in a row }
      const fetched = new Map()
      let busy = false
      const tick = async () => {
        if (stopped || busy) return
        const bars = ctx.bars()
        const settings = ctx.settings()
        if (!bars.length) return
        const gap = int(settings.strikeGap, 50, 1)
        const interval = ctx.interval?.() || '1m'
        const { exchange, root } = contractsOf(settings)
        if (!expiriesKnown(exchange, root, () => void tick())) return
        const days = daysOf(bars, settings)
        const lastDay = days.length ? days[days.length - 1].day : null
        const now = Date.now() / 1000
        // Live refresh only while the market is open today; a finished day is
        // fetched once. Only strikes near the money are re-read, not the
        // whole day's range, to spare the broker's request allowance.
        const today = zonedDayIndex(now, ZONE)
        const nowM = minuteOf(now)
        const marketOpen = nowM >= 9 * 60 + 15 && nowM <= 15 * 60 + 31
        const uExchange = underlyingExchange(settings)
        // The underlying first: its prices decide which strikes are needed.
        const spotJobs = []
        for (const { day, idx } of days) {
          const from = bars[idx[0]].time
          const to = bars[idx[idx.length - 1]].time + 3600
          const key = `spot|${day}|${root}`
          const f = fetched.get(key)
          const live = day === lastDay && day === today && marketOpen
          if (f && (f.fails ? f.fails >= 3 || now - f.at < 60 : !live || now - f.at < 20)) continue
          fetched.set(key, { at: now, fails: f?.fails ?? 0 })
          spotJobs.push(
            ctx
              .requestBars({ symbol: root, exchange: uExchange, interval, from, to, signal: ctx.signal })
              .then((rows) => {
                fetched.set(key, { at: now, fails: 0 })
                if (!stopped && rows?.length) store.spot.set(day, [...rows].sort((a, b) => a.time - b.time))
              })
              .catch(() => {
                fetched.set(key, { at: now, fails: (f?.fails ?? 0) + 1 })
              })
          )
        }
        if (spotJobs.length) {
          busy = true
          await Promise.all(spotJobs).finally(() => {
            busy = false
          })
          if (stopped) return
          store.rev += 1
        }
        const jobs = []
        for (const { day, idx } of days) {
          const exp = expiryFor(day, settings)
          const from = bars[idx[0]].time
          const to = bars[idx[idx.length - 1]].time + 3600
          const spotRows = store.spot.get(day) ?? []
          const spot = spotRows.length ? spotRows[spotRows.length - 1].close : null
          for (const k of strikesFor(spotRows, gap)) {
            for (const side of ['CE', 'PE']) {
              const sym = symbolOf(settings, exp, k, side)
              const key = `${day}|${sym}`
              const f = fetched.get(key)
              if (f) {
                if (f.fails) {
                  // A symbol the broker refused (wrong expiry, holiday): try
                  // again after a minute, and give up after three refusals.
                  if (f.fails >= 3 || now - f.at < 60) continue
                } else {
                  const live = day === lastDay && day === today && marketOpen && spot != null && Math.abs(k - spot) <= 2 * gap
                  if (!live || now - f.at < 20) continue
                }
              }
              fetched.set(key, { at: now, fails: f?.fails ?? 0 })
              jobs.push(
                ctx
                  .requestBars({ symbol: sym, exchange, interval, from, to, signal: ctx.signal })
                  .then((rows) => {
                    if (stopped) return
                    fetched.set(key, { at: now, fails: 0 })
                    if (!rows?.length) return
                    store.legs.set(key, [...rows].sort((a, b) => a.time - b.time))
                  })
                  .catch(() => {
                    fetched.set(key, { at: now, fails: (f?.fails ?? 0) + 1 })
                  })
              )
            }
          }
        }
        if (jobs.length) {
          busy = true
          await Promise.all(jobs).finally(() => {
            busy = false
          })
          if (stopped) return
          store.rev += 1
        }
        if (jobs.length || spotJobs.length) ctx.requestRecompute()
      }
      void tick()
      const timer = setInterval(() => void tick(), 5000)
      return () => {
        stopped = true
        clearInterval(timer)
      }
    },

    calc(bars, settings, store) {
      const exp = String(settings.expiry ?? '').trim()
      if (exp && !/^\d{2}[A-Za-z]{3}\d{2}$/.test(exp))
        throw new IndicatorInputError('Expiry must look like 09DEC26, or be left blank for the nearest one.')
      return run(bars, settings, store ?? {}).out
    },

    background({ bars, settings }) {
      if (settings.showBg === false) return bars.map(() => null)
      const r = seen(bars, settings)
      return r.inPos.map((p) => (p ? 'rgba(33,150,243,0.12)' : null))
    },

    markers({ bars, settings }) {
      const r = seen(bars, settings)
      const shape = { entry: 'triangleDown', exit: 'xcross', sq: 'square' }
      const color = { entry: '#00e676', exit: '#ff5252', sq: '#9e9e9e' }
      return r.events.map((e) => ({
        time: bars[e.i].time,
        position: 'paneTop',
        shape: shape[e.kind],
        size: 'small',
        color: color[e.kind],
      }))
    },

    draws({ bars, settings }) {
      if (settings.showLabels === false) return []
      const r = seen(bars, settings)
      const mins = int(settings.exitMinutes, 10, 1)
      return r.events.map((e) => ({
        kind: 'label',
        at: { time: bars[e.i].time, price: e.price },
        text:
          e.kind === 'entry'
            ? `SELL ${e.strike}\n${fmt(e.price)}`
            : `${e.kind === 'sq' ? 'SQ-OFF' : `EXIT ${mins}m>VWAP`} ${e.strike}\n${fmt(e.price)} (${fmt(e.pts)})`,
        color: e.kind === 'entry' ? '#2e7d32' : e.kind === 'sq' ? '#757575' : '#c62828',
        textColor: '#ffffff',
        fontSize: 10,
        verticalAlign: e.kind === 'entry' ? 'top' : 'bottom',
      }))
    },

    table({ bars, settings }) {
      if (settings.showTable === false || !bars.length) return null
      const s = seen(bars, settings).status
      const mult = int(settings.lotSize, 65, 1) * int(settings.lots, 1, 1)
      const up = '#00e676'
      const dn = '#ff5252'
      // The text colours are chosen for a dark ground, so the table carries its own
      // dark background: on the light chart the bare cells were unreadable.
      const bg = 'rgba(15,17,26,0.85)'
      const row = (k, v, c) => [
        { text: k, textColor: '#e6e9ef', bgColor: bg },
        { text: v, textColor: c, bgColor: bg },
      ]
      const money = (p) => `${fmt(p)} / Rs ${Math.round(p * mult)}`
      return {
        rows: [
          row('Status', s.text, s.text === 'SHORT STRADDLE' ? up : '#ffeb3b'),
          row('Strike', s.strike == null ? '-' : String(s.strike), '#e6e9ef'),
          row('Straddle', fmt(s.straddle), s.straddle != null && s.vwap != null && s.straddle < s.vwap ? up : dn),
          row('VWAP', fmt(s.vwap), '#ff9800'),
          row('Entry', fmt(s.entry), '#00bcd4'),
          row('Open P&L', money(s.openPts), s.openPts >= 0 ? up : dn),
          row('Day P&L', money(s.dayPts), s.dayPts >= 0 ? up : dn),
          row('Trades', String(s.trades), '#e6e9ef'),
          row('Symbol', s.symbol, '#9e9e9e'),
        ],
        options: { position: 'top-right', cellWidth: 'auto', fontSize: 'auto' },
      }
    },

    alerts: [
      { id: 'entry', title: 'Straddle entry (sell, below VWAP)', when: (c) => eventAt(c, 'entry') },
      { id: 'exit', title: 'Straddle exit (above VWAP for N minutes)', when: (c) => eventAt(c, 'exit') },
      { id: 'sq', title: 'Straddle square-off', when: (c) => eventAt(c, 'sq') },
    ],
  })

  function eventAt({ bars, settings, index }, kind) {
    return seen(bars, settings).events.some((e) => e.i === index && e.kind === kind)
  }
}
