/**
 * OI Profile — live open interest bars pinned to the right edge of the pane,
 * the way option analytics platforms draw their own OI profile.
 *
 * The first version used `draws()` box geometry (time+price anchored), which
 * scrolls with the data — fine for a trendline anchored to a pivot, wrong
 * here: these bars stay glued to the screen's right edge regardless of
 * pan/zoom. That's screen-space, not data-space, so `draws()` cannot express
 * it (its anchors are always `{time, price}`). `ctx.addPrimitive()` is the
 * documented escape hatch for exactly this — a raw `IPrimitive` with its own
 * `draw(ctx, rc)` gets `rc.plotWidth` (the pane's pixel width, screen space)
 * and `rc.priceScale.priceToY(price)` (price -> pixel, always current), so
 * "flush against the right edge" is just `x = rc.plotWidth - barWidthPx`,
 * recomputed every frame.
 *
 * This also means the calc/store/draws round-trip from the first version
 * (broadcasting the chain onto the last bar's plot slot, since draws() never
 * sees `store`) is gone entirely: the primitive's `draw()` reads a plain
 * closure variable updated directly by the poller in `attach()`. No plot
 * column carries the data any more; `plots` still needs one entry (the
 * contract requires at least one), so it's a hidden no-op line.
 *
 * Expiries: the profile can sum several expiries. Leave the
 * pick list blank and it fetches the nearest N option expiries for the
 * underlying itself; tick the ones you want to pin it to exactly those.
 *
 * Load: the strike window is a setting (5/10/25/50 around ATM) because every
 * strike is two legs to quote and, for the change columns, one broker history
 * call each - narrowing it is the fastest thing a user can do about load.
 * Beyond that: the exchange republishes open interest every few minutes, so polling
 * faster than that buys nothing and costs a multiquote over ~80 legs each
 * time. This asks for no candles (the chart already has bars), refreshes on a
 * three-minute beat with a random 0-10s offset so many open charts do not
 * stampede the broker in the same instant, and refreshes not at all while the
 * tab is hidden or the market is closed. The backend shares one answer across
 * every client for a short TTL, so a second chart on the same underlying is
 * free.
 */

const RED = '#ef4444'
const GREEN = '#22c55e'
const ZERO_LINE_COLOR = '#94a3b8'
const OUTLINE_COLOR = '#e2e8f0'
const MAX_PAIN_COLOR = '#eab308'
const TOOLTIP_BG = 'rgba(23, 23, 23, 0.94)'
const TOOLTIP_FG = '#f8fafc'
// Solid, unlike the hover box: it stays up, and candles showing through made its figures hard to read.
const TABLE_BG = '#171717'
const TABLE_LABEL = '#a3aab5'
const TABLE_RULE = 'rgba(148, 163, 184, 0.22)'
const HOVER_ID = 'oi-profile-strike:'

// Open interest is read in lakhs and crores by everyone who trades these, and
// that is how option analytics tools print it, so "26.37L" rather than "2,637,000".
function formatLakh(value) {
  const n = Number(value) || 0
  const sign = n < 0 ? '-' : ''
  const abs = Math.abs(n)
  if (abs >= 1e7) return `${sign}${(abs / 1e7).toFixed(2)}Cr`
  if (abs >= 1e5) return `${sign}${(abs / 1e5).toFixed(2)}L`
  if (abs >= 1e3) return `${sign}${(abs / 1e3).toFixed(2)}K`
  return `${sign}${Math.round(abs)}`
}

// "+26.37L (+43.3%)": the day's change in OI, signed, and its size against
// what the strike carried into the day. A strike that carried nothing in has
// no percentage to give, so it reads "new".
function changeText(oi, prev) {
  const chg = (Number(oi) || 0) - (Number(prev) || 0)
  const sign = chg > 0 ? '+' : ''
  const pct = prev > 0 ? `${sign}${((chg / prev) * 100).toFixed(1)}%` : 'new'
  return `${sign}${formatLakh(chg)} (${pct})`
}

// Option analytics tools commonly read calls as resistance and paint them red; the rest of
// OpenAlgo, including the /oiprofile page, paints calls green. Both are in
// use, so the chart offers both rather than picking a side.
const COLOR_SCHEMES = {
  'calls-red': { ce: RED, pe: GREEN },
  openalgo: { ce: GREEN, pe: RED },
}

/**
 * The strike where option buyers lose the most, which is where the writers
 * would rather see expiry settle. Payoff to holders at each candidate
 * settlement, summed over every strike; the cheapest one wins.
 *
 * Computed over every strike the profile fetched (Strikes Around ATM either
 * side), never just the ones that happen to be on screen. It is not the whole
 * option chain: open interest beyond that window is left out, so the marker
 * is labelled as window-limited. A wider window moves it closer to the
 * full-chain figure. Never the on-screen strikes: max pain is a property of
 * the open interest, and one that moved
 * every time the user zoomed would be worse than none at all.
 *
 * ponytail: O(strikes^2) over the ~41 rows the chain carries, which is under
 * two thousand operations, and it is memoised per chain - move it to the
 * service only if the chain ever grows by an order of magnitude.
 */
function maxPainStrike(chain) {
  let best = null
  for (const settle of chain) {
    const settleStrike = Number(settle.strike)
    if (!Number.isFinite(settleStrike)) continue
    let pain = 0
    for (const r of chain) {
      const strike = Number(r.strike)
      if (!Number.isFinite(strike)) continue
      if (settleStrike > strike) pain += (Number(r.ce_oi) || 0) * (settleStrike - strike)
      if (settleStrike < strike) pain += (Number(r.pe_oi) || 0) * (strike - settleStrike)
    }
    if (best === null || pain < best.pain) best = { strike: settleStrike, pain }
  }
  return best?.strike ?? null
}

/**
 * The chain as one expiry sees it, for max pain.
 *
 * Max pain is where ONE expiry settles. With several expiries combined, the
 * bars sum their open interest per strike, and a max pain taken over that sum
 * is a blend no contract ever settles at. So it is taken over the legs of the
 * nearest expiry alone, picked by symbol prefix (NIFTY + 22SEP26), each at its
 * live OI where `legOi` has one.
 *
 * Returns null when the chain carries no legs to filter, so the caller keeps
 * the summed chain rather than computing max pain over nothing.
 */
export function nearestExpiryRows(chain, prefix, legOi = (leg) => Number(leg.oi) || 0) {
  if (!prefix) return null
  const p = String(prefix).toUpperCase()
  let sawLeg = false
  const rows = chain.map((row) => {
    const sum = (legs) => {
      let total = 0
      for (const leg of legs ?? []) {
        if (!String(leg.symbol).toUpperCase().startsWith(p)) continue
        sawLeg = true
        total += legOi(leg)
      }
      return total
    }
    return { strike: row.strike, ce_oi: sum(row.ce_legs), pe_oi: sum(row.pe_legs) }
  })
  return sawLeg ? rows : null
}

export { maxPainStrike }

// A label's height with its backing, in CSS pixels.
const LABEL_PX = 14

const touching = (a, b) => a.x < b.x + b.w && b.x < a.x + a.w && a.y < b.y + b.h && b.y < a.y + a.h

/**
 * `box` moved left until it touches none of `taken`. Left, because the bars and
 * the price axis are on the right.
 */
export function clearOf(box, taken) {
  let at = box
  for (let hit = at; hit; ) {
    hit = taken.find((t) => touching(at, t))
    if (hit) at = { ...at, x: hit.x - at.w - 6 }
  }
  return at
}

/**
 * Where the support, resistance and max pain names go, null for one with no room. `wants` are
 * { y, w, above } in order of importance, `above` for the side tried first. The bars run from
 * `left` to `right`, `half` tall each way from the strikes at `rows`. A name goes above its
 * strike's call bar or below its put bar, one line further when another name or something in
 * `taken` is there: on expiry day all three can be one strike. It never covers a bar or passes
 * one. Where the strikes are too close for that it goes left of `beside`, at its own line, or
 * nowhere when `beside` is null because the table names the levels.
 */
export function placeLabels(wants, { left, right, height, half, rows, taken, beside }) {
  const bars = rows.map((y) => ({ x: left, y: y - half, w: right - left, h: half * 2 }))
  const placed = []
  for (const { y, w, above } of wants) {
    const box = (x, top) => ({ x, y: top, w, h: LABEL_PX - 2 })
    const inTheWay = [...taken, ...placed.filter(Boolean)]
    const onSide = (up) => {
      for (const further of [0, LABEL_PX]) {
        const b = box(Math.min(left, right - w), up ? y - half - LABEL_PX - further : y + half + 2 + further)
        if (b.y < 0 || b.y + b.h > height || bars.some((t) => touching(b, t))) return null
        if (!inTheWay.some((t) => touching(b, t))) return b
      }
      return null
    }
    const aside = beside == null ? null : clearOf(box(beside - w - 6, y - LABEL_PX / 2 + 1), inTheWay)
    placed.push(onSide(above) ?? onSide(!above) ?? aside)
  }
  return placed
}

// Height of the two columns' names with their backing.
const CAPTION_PX = 16

/**
 * Top of the two columns' names: the foot of the pane, or just above the bars that reach it.
 * With the strikes too close together for that, the foot.
 */
export function captionTop(rows, half, height) {
  const foot = height - CAPTION_PX - 4
  const barAt = (top) => rows.find((y) => y - half < top + CAPTION_PX && y + half > top)
  const low = barAt(foot)
  if (low === undefined) return foot
  const over = low - half - CAPTION_PX - 2
  return over < 0 || barAt(over) !== undefined ? foot : over
}

/**
 * The window's rows plus the nearest expiry's strikes outside it, which the
 * server sends at the previous session's closing OI (`beyond_window`). Max
 * pain over the window alone leans to the window's middle: on 50 days against
 * NSE's closing file it matched the whole chain on 15, BANKNIFTY up to 2000
 * points off; with the rows beyond added it matched on 40 and was never more
 * than three strikes off. A strike the window holds is never taken from beyond.
 */
export function withBeyond(rows, beyond) {
  if (!Array.isArray(rows) || !Array.isArray(beyond) || !beyond.length) return rows
  const held = new Set(rows.map((r) => Number(r.strike)))
  const extra = beyond.filter((r) => Number.isFinite(Number(r.strike)) && !held.has(Number(r.strike)))
  return extra.length ? [...rows, ...extra] : rows
}

/**
 * The walls: the strike at or below `ref` holding the most put open interest
 * (support) and the one at or above it holding the most call open interest
 * (resistance). Over the strikes fetched, like max pain. Null when the chain
 * has none on that side.
 */
export function wallStrikes(chain, ref) {
  if (!Array.isArray(chain) || ref == null || !Number.isFinite(Number(ref))) return { support: null, resistance: null }
  let support = null
  let resistance = null
  for (const r of chain) {
    const k = Number(r.strike)
    if (!Number.isFinite(k)) continue
    const pe = Number(r.pe_oi) || 0
    const ce = Number(r.ce_oi) || 0
    if (k <= ref && pe > 0 && (support === null || pe > support.oi)) support = { strike: k, oi: pe }
    if (k >= ref && ce > 0 && (resistance === null || ce > resistance.oi)) resistance = { strike: k, oi: ce }
  }
  return { support: support?.strike ?? null, resistance: resistance?.strike ?? null }
}

/**
 * Today's change summed over the strikes fetched: calls and puts, and their
 * ratio (puts added over calls added). Null when the change is not known yet
 * or nothing was added on the call side to divide by.
 */
export function changeSummary(chain) {
  if (!Array.isArray(chain)) return null
  let ce = 0
  let pe = 0
  for (const r of chain) {
    ce += Number(r.ce_oi_change) || 0
    pe += Number(r.pe_oi_change) || 0
  }
  return { ce, pe, ratio: ce > 0 && pe > 0 ? pe / ce : null }
}

/**
 * Whether a strike side's change in OI is known: at least one of its contracts
 * has yesterday's OI (`base`). A side with no contract list at all comes from
 * an older server, which only ever sent known changes.
 */
function changeKnown(legs) {
  if (!Array.isArray(legs) || legs.length === 0) return true
  return legs.some((leg) => leg?.base != null)
}

/**
 * Half the height of one strike row, in pixels. Few strikes on screen get fat
 * readable rows; a crowded pane gets thin ones that cannot overlap.
 */
function rowHalfHeight(rows) {
  const n = rows.length
  // Never taller than the real spacing between neighbouring strikes. The
  // sizes below assume a full-height pane; in a small pane (a multi-chart
  // grid) a 20px half row over strikes 12px apart drew every row over its
  // neighbours.
  let minGap = Infinity
  for (let i = 1; i < n; i++) minGap = Math.min(minGap, Math.abs(rows[i].y - rows[i - 1].y))
  const fit = Number.isFinite(minGap) ? Math.max(1.5, minGap / 2) : Infinity
  let half
  if (n < 5) half = 20
  else if (n < 10) half = 15
  else if (n < 15) half = 10
  else if (n < 20) half = 7.5
  else half = Math.max(2, Math.min(5, Math.abs(rows[n - 1].y - rows[0].y) / n / 2))
  return Math.min(half, fit)
}

/** The Mode setting as one of 'oi', 'change' or 'both'. */
function modeOf(settings) {
  const m = settings.mode
  return m === 'oi' || m === 'both' ? m : 'change'
}

// Space between the change column and the open interest column in Both, so
// the change bars' right edge cannot read as the start of the OI bars.
const COLUMN_GAP_PX = 14
// Room left between the bars and whatever another study draws to their left.
const EDGE_GAP_PX = 10

const TABLE_ROW_PX = 15
const TABLE_PAD_PX = 7
// The least room between the table's sides, for a sentence to wrap in before there are figures.
const TABLE_MIN_PX = 150
// Room between the table and the bars for an amount written beside them.
const AMOUNT_ROOM_PX = 72
// The chart's own text at the top: the symbol with its prices, and under it, this far across,
// the order buttons and a row for each study. The page says where those rows end
// (shareLegendBottom in primitiveVisibility.ts); one that does not is taken to have two.
const SYMBOL_ROW_PX = 30
const LEGEND_ROOM_PX = 720
const LEGEND_BOTTOM_PX = 116
// What the foot of a pane can hold: the chart's logo and zoom buttons, Writer Flow's colour key.
const FOOT_PX = 52

/**
 * Where the information table goes for one of its nine places, and how many of its `count` rows
 * the pane has room for. `right` is where the bars' side of the pane begins, `legendBottom` where
 * the chart's own rows end. The table stays clear of both while the pane is wide enough for it.
 */
export function tableSpot(place, w, count, { width, height, right, legendBottom }) {
  const [row, side] = String(place).split('-')
  const last = right - w
  const centred = (width - w) / 2
  const across = { left: 8, right: last, center: centred <= last ? centred : (8 + last) / 2 }[side] ?? 8
  const x = Math.round(Math.max(4, Math.min(across, last)))
  const top = x < LEGEND_ROOM_PX ? legendBottom + 6 : SYMBOL_ROW_PX
  const fit = Math.floor((height - top - TABLE_PAD_PX) / TABLE_ROW_PX)
  const shown = Math.max(1, Math.min(count, fit))
  const h = shown * TABLE_ROW_PX + TABLE_PAD_PX
  const down = { middle: (height - h) / 2, bottom: height - h - FOOT_PX }[row] ?? top
  return { x, y: Math.round(Math.max(top, down)), w, h, shown }
}

/** `text` broken at its spaces into lines no wider than `max`. */
function wrapped(text, max, measure) {
  const lines = []
  for (const word of text.split(' ')) {
    const longer = `${lines.at(-1)} ${word}`
    if (lines.length && measure(longer) <= max) lines[lines.length - 1] = longer
    else lines.push(word)
  }
  return lines
}

/**
 * How wide each bar column is, and the gap between them. One column is the
 * Max Bar Width setting. Both draws two columns of that width, unless the pair
 * would take more than 60% of the pane, the share one column is capped at:
 * then they share it, so a narrow pane keeps its candles visible.
 */
function columnWidths(rc, settings, valueMode) {
  const cap = rc.plotWidth * 0.6
  const want = Math.max(20, Number(settings.barWidth) || 140)
  if (valueMode !== 'both') {
    const width = Math.min(cap, want)
    return { width, gap: 0, total: width }
  }
  const width = Math.max(20, Math.min(want, (cap - COLUMN_GAP_PX) / 2))
  return { width, gap: COLUMN_GAP_PX, total: width * 2 + COLUMN_GAP_PX }
}

/**
 * The settings that change what the server is asked for. A change to any of
 * them clears the chart and refetches; a change to anything else (colours, bar
 * width, the markers) only has to repaint, which happens on the next frame.
 *
 * Mode and the outline are not here: they choose which columns of the same
 * answer are drawn. Keying on them cleared the chart and refetched both passes
 * on every toggle, although the change columns were usually already loaded.
 * viewKey() handles them.
 */
function dataKey(settings, symbol) {
  return [
    resolveUnderlying(settings, symbol),
    resolveExchange(settings, resolveUnderlying(settings, symbol)),
    String(settings.expiryDate ?? '').toUpperCase(),
    String(settings.expiries ?? 1),
    String(settings.strikes ?? 25),
  ].join('|')
}

/** The settings that only choose what is drawn from the data already held. */
function viewKey(settings) {
  return [
    modeOf(settings),
    settings.outline === false ? 'plain' : 'outline',
  ].join('|')
}

/** The chart's own symbol is a good default: NIFTY30OCT25FUT -> NIFTY. */
export function resolveUnderlying(settings, symbol) {
  const typed = String(settings.underlying ?? '').trim().toUpperCase()
  if (typed) return typed
  return firstLeg(String(symbol ?? '').toUpperCase())
    // A future or an option charted on its own is still a view of its
    // underlying, so strip the contract off and profile what it is written on.
    // Without the option case, charting TMPV29SEP26320CE asked the backend for
    // the strikes of an option, which cannot exist: two failed calls and two
    // console errors every time an option was charted.
    .replace(/\d{2}[A-Z]{3}\d{2}FUT$/, '')
    .replace(/\d{2}[A-Z]{3}\d{2}[\d.]*(?:CE|PE)$/, '')
    // '&' and '-' are part of real underlyings (M&M, BAJAJ-AUTO). Stripping
    // them asked for "MM" and "BAJAJAUTO", which have no expiries, and the
    // profile stayed blank on those charts.
    .replace(/[^A-Z0-9&-]/g, '')
}

/**
 * The first instrument of an expression chart, without its exchange: a
 * straddle charted as NFO:NIFTY15DEC2625950CE+NFO:NIFTY15DEC2625950PE is a view
 * of NIFTY. Read whole, it asked the server for "NFONIFTY15DEC2625950" and an
 * option chain that cannot exist, a broker call every refresh (9-Dec-2026).
 * A plain symbol comes back as it is; '-' and '&' stay, as BAJAJ-AUTO and M&M
 * carry them, and a '-' starts a new leg only before an exchange prefix.
 */
export function firstLeg(symbol) {
  if (!/[:+*/()\s]/.test(symbol)) return symbol
  const legs = symbol
    .split(/[+*/()\s]+|-(?=[A-Z_]+:)/)
    .map((leg) => leg.replace(/^[A-Z_]+:/, ''))
    .filter((leg) => /[A-Z]/.test(leg))
  return legs[0] ?? ''
}

/**
 * The expiries a hand-picked list (Expiry Used) still names. A picked series
 * that no longer trades is dropped and named in `dropped`: 08DEC26, saved in a
 * layout, was still asked for on 9-Dec-2026 for NIFTY and for BHEL, which never
 * had it, each answer a wasted broker call and a profile of nothing. With none
 * left the nearest `count` listed ones stand in. `listed` is null when the
 * lookup failed, and then the pick is used as it is.
 */
export function pickedExpiries(picked, listed, count) {
  if (!Array.isArray(listed) || listed.length === 0) return { expiries: picked, dropped: [] }
  const keep = picked.filter((e) => listed.includes(e))
  const dropped = picked.filter((e) => !listed.includes(e))
  return { expiries: keep.length > 0 ? keep : listed.slice(0, Math.max(1, count)), dropped }
}

/** Whether the Exchange setting is left on Auto (or was never set). */
function isAutoExchange(settings) {
  const typed = String(settings.exchange ?? '').trim().toUpperCase()
  return !typed || typed === 'AUTO'
}

// Where Auto looks for an underlying's options when its first guess has none.
const FNO_EXCHANGES = ['NFO', 'BFO', 'MCX']

/** HH:MM in the chart's zone, for the table. */
function clockTime(ms, timeZone) {
  try {
    return new Intl.DateTimeFormat('en-GB', {
      hour: '2-digit',
      minute: '2-digit',
      hour12: false,
      timeZone: timeZone || undefined,
    }).format(ms)
  } catch {
    return new Date(ms).toTimeString().slice(0, 5)
  }
}

/**
 * The F&O exchange to try first for the underlying's options. Left on Auto -
 * which is the default - the BSE indices go to BFO and everything else to NFO,
 * so a SENSEX chart needs no setting at all; an underlying with no options
 * there (CRUDEOIL, GOLD) is then found on the other F&O exchanges by
 * resolveExpiries. A saved 'NFO', 'BFO' or 'MCX' always wins.
 */
function resolveExchange(settings, underlying) {
  const typed = String(settings.exchange ?? '').trim().toUpperCase()
  if (typed && typed !== 'AUTO') return typed
  return /^(SENSEX|BANKEX)/.test(underlying) ? 'BFO' : 'NFO'
}

// When a series stops trading on its expiry day, IST. MCX options run into
// the evening session (23:30 in summer, 23:55 in winter); the later is used.
const EXPIRY_CLOSE_IST = { CDS: [12, 30], BCD: [12, 30], MCX: [23, 55] }
// NSE and BSE equity options, by the expiry day, newest first: from
// 7-Dec-2026 (SEBI's circular of 15-Oct-2026) an expiring index series stops
// at 15:30 and a stock series at 15:45; from 3-Aug-2026 every series ran to
// 15:40; before that, 15:30. NIFTY 08DEC26 stopped at 15:30 on its expiry day.
const EQUITY_EXPIRY_CLOSES = [
  { since: Date.UTC(2026, 11, 7), index: [15, 30], stock: [15, 45] },
  { since: Date.UTC(2026, 7, 3), index: [15, 40], stock: [15, 40] },
]
const INDEX_UNDERLYINGS = /^(NIFTY|BANKNIFTY|FINNIFTY|MIDCPNIFTY|NIFTYNXT50|SENSEX|BANKEX|SENSEX50)$/
const MONTHS = ['JAN', 'FEB', 'MAR', 'APR', 'MAY', 'JUN', 'JUL', 'AUG', 'SEP', 'OCT', 'NOV', 'DEC']

/**
 * What the table calls the session a change belongs to: "Today", or its
 * date ("8 Dec") when it is an earlier one, as before the open, when the open
 * interest on screen is still the last session's close. Pure.
 */
export function changeLabel(session, now = Date.now()) {
  const m = /^(\d{4})-(\d{2})-(\d{2})$/.exec(String(session ?? ''))
  if (!m) return 'Today'
  const todayIst = new Date(now + 19800 * 1000).toISOString().slice(0, 10)
  if (session === todayIst) return 'Today'
  const month = MONTHS[Number(m[2]) - 1]
  return month ? `${Number(m[3])} ${month[0]}${month.slice(1).toLowerCase()}` : 'Today'
}

/**
 * The expiries in `list` (as the search API spells them, 08-DEC-26) that
 * still trade at `now`. The list comes from the symbol master, which keeps a
 * series until the next morning's download: at 03:47 on 9-Dec-2026 the chart
 * read the 08DEC26 series, settled the afternoon before, and drew its walls
 * for the day ahead. A finished series is skipped only when a later one is
 * listed; a list holding nothing later is returned as it is. An NSE or BSE
 * series is read as an index's unless `underlying` names a stock.
 */
export function liveExpiries(list, exchange, now = Date.now(), underlying = '') {
  const fixed = EXPIRY_CLOSE_IST[String(exchange).toUpperCase()]
  const stock = Boolean(underlying) && !INDEX_UNDERLYINGS.test(String(underlying).toUpperCase())
  const open = list.filter((e) => {
    const m = /^(\d{1,2})-?([A-Z]{3})-?(\d{2})$/.exec(String(e).toUpperCase())
    const month = m ? MONTHS.indexOf(m[2]) : -1
    if (month < 0) return true
    const day = Date.UTC(2000 + Number(m[3]), month, Number(m[1]))
    const era = EQUITY_EXPIRY_CLOSES.find((x) => day >= x.since)
    const [hh, mm] = fixed ?? (era ? (stock ? era.stock : era.index) : [15, 30])
    const closeUtc = day + (hh * 60 + mm) * 60000 - 19800 * 1000
    return closeUtc > now
  })
  return open.length > 0 ? open : list
}

/** Every option expiry for an underlying that still trades, as DDMMMYY; null when the lookup failed. */
async function fetchListedExpiries(exchange, underlying) {
  const url =
    `/search/api/expiries?exchange=${encodeURIComponent(exchange)}` +
    `&underlying=${encodeURIComponent(underlying)}&instrumenttype=options`
  const res = await fetch(url, { credentials: 'same-origin' })
  if (!res.ok) return null
  const body = await res.json()
  const list = Array.isArray(body?.expiries) ? body.expiries : []
  // The search API answers 26-NOV-25; the profile endpoint wants 26NOV25.
  return liveExpiries(list, exchange, Date.now(), underlying).map((e) => String(e).replace(/-/g, '').toUpperCase())
}

/**
 * Nearest `count` option expiries for an underlying that still trade, as DDMMMYY. Throws when
 * the lookup failed: read as none, it told the trader to check settings that were right.
 */
async function fetchNearestExpiries(exchange, underlying, count) {
  const listed = await fetchListedExpiries(exchange, underlying)
  if (listed === null) throw new Error('expiry lookup refused')
  return listed.slice(0, count)
}

const DAY_MS = 86_400_000
const IST_OFFSET_MS = 19_800_000
// The server gives one answer to everyone who asks within this long, so it can be this old.
const ANSWER_SHARED_MS = 60_000

/**
 * Whether a contract's last trade (epoch ms) was before today, IST.
 *
 * Until a contract trades, the feed repeats the last open interest it carried, which can miss
 * the exchange's settled close: laid over the profile, it is a change nobody made (1-Jan-2027,
 * NIFTY 02FEB27 24350 Put, -195). No time says nothing, and neither does one over five years
 * old, longer than any option is listed: that clock is not known (some feeds count seconds
 * from 1980, which reads as ten years ago).
 */
export function lastTradedBeforeToday(lastTrade, now = Date.now()) {
  const midnight = Math.floor((now + IST_OFFSET_MS) / DAY_MS) * DAY_MS - IST_OFFSET_MS
  return lastTrade < midnight && lastTrade > midnight - 5 * 366 * DAY_MS
}

/** The live OI to show for a contract, from the page's ticks by symbol; null leaves the answer's. */
function liveFigure(ticks, symbol, answeredAt, now) {
  const t = ticks.get(String(symbol).toUpperCase())
  if (!t || !(t.oi > 0) || t.at < answeredAt - ANSWER_SHARED_MS) return null
  return lastTradedBeforeToday(t.traded, now) ? null : t.oi
}

/**
 * Lay live OI over a polled chain. Mirrors frontend/src/lib/oiProfileLive.ts,
 * so the chart and the /oiprofile page never disagree about a strike:
 * - a contract with a usable tick takes the tick's OI, everything else keeps
 *   the polled number;
 * - a 0 tick is unknown (some adapters send 0 for "not in this packet"), never
 *   an emptied contract;
 * - a tick from before the answer (`answeredAt`, epoch ms) gives way to it, and
 *   one from after it stands until the next answer, however quiet the contract
 *   then is: dropped for its age, the bar went back to an older figure;
 * - a contract that has not traded today keeps the polled number, its close;
 * - the change is the sum over contracts with a known anchor (`base`) of
 *   `oi - base`, exactly as the server builds it. With no anchor at all it
 *   stays as polled.
 *
 * `liveOi` maps an uppercased symbol to `{ oi, at, traded }` (epoch ms).
 */
export function overlayLiveOi(chain, liveOi, answeredAt = 0, now = Date.now()) {
  let live = 0
  const next = chain.map((row) => {
    const out = { ...row }
    for (const side of ['ce', 'pe']) {
      const legs = row[`${side}_legs`]
      if (!Array.isArray(legs) || legs.length === 0) continue
      let total = 0
      let change = 0
      let sawLive = false
      for (const leg of legs) {
        const tick = liveFigure(liveOi, leg.symbol, answeredAt, now)
        const oi = tick ?? (Number(leg.oi) || 0)
        total += oi
        if (tick !== null) {
          sawLive = true
          live += 1
        }
        if (leg.base != null) change += oi - leg.base
      }
      if (!sawLive) continue
      out[`${side}_oi`] = total
      if (legs.some((leg) => leg.base != null)) out[`${side}_oi_change`] = change
    }
    return out
  })
  return { chain: next, live }
}

/**
 * The last answer per selection, kept across indicator instances.
 *
 * The /trading settings dialog does not hand an instance its new settings: Ok
 * removes the indicator and attaches a fresh one. Every Mode switch therefore
 * started from nothing - bars cleared, "loading" shown, both passes asked for
 * again - although the answer in hand was seconds old. A new instance paints
 * from here at once, and asks the server only when this is older than a
 * refresh beat. Bounded: a handful of selections, oldest dropped first.
 */
const lastAnswers = new Map()
const LAST_ANSWERS_MAX = 16 // each answer is held under its settings and under what was asked

function rememberAnswer(key, answer) {
  lastAnswers.delete(key)
  lastAnswers.set(key, answer)
  while (lastAnswers.size > LAST_ANSWERS_MAX) lastAnswers.delete(lastAnswers.keys().next().value)
}

/** Drops every remembered answer. For tests, which each expect a cold start. */
export function forgetAnswers() {
  lastAnswers.clear()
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
// candles sat under the streaks and this study's text ran into them).
function edgeKey(canvas) {
  const el = canvas && canvas.canvas
  const pane = el && typeof el === 'object' ? el.parentElement : null
  return pane && typeof pane === 'object' ? pane : canvas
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

// The label columns other studies keep beside those strips, such as Option Levels' strikes
// (see writer_flow_live.js).
const RIGHT_LABELS = (globalThis.__oaRightLabels ??= new WeakMap())

function rightLabelsHeld(canvas) {
  const holders = RIGHT_LABELS.get(edgeKey(canvas)) ?? new Map()
  return Math.max(0, ...[...holders.values()].map((held) => held.width))
}

// Keep the latest candle clear of the right-edge strips (see writer_flow_live.js).
export function keepLatestClear(rc, px) {
  const ts = rc?.timeScale
  if (!ts || typeof ts.setRightOffset !== 'function' || !(px > 0)) return
  const spacing = Number(ts.barSpacing) || 0
  const now = Number(ts.rightOffset)
  if (!(spacing > 0) || !Number.isFinite(now) || now < 0) return
  const need = Math.ceil((px + 12) / spacing)
  if (now < need) ts.setRightOffset(need)
}

// A label drawn over bars or stripes, on a backing so it reads.
function labelOnBacking(c, text, x, top, dpr) {
  const w = c.measureText(text).width / dpr
  const h = 12
  c.save()
  c.globalAlpha = 0.75
  c.fillStyle = TOOLTIP_BG
  c.fillRect((x - 2) * dpr, top * dpr, (w + 4) * dpr, h * dpr)
  c.restore()
  c.textBaseline = 'top'
  c.fillText(text, x * dpr, top * dpr)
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

// The part of a bar that has just changed: a colour neither side's bars, the
// walls nor max pain use, and readable on the light and the dark chart.
const FRESH_COLOR = '#3b82f6'
// The bar slides to its new size, then blinks, for this long altogether.
const SLIDE_MS = 700
const BLINK_MS = 2400
// The changed part is drawn at least this wide: 1L on a total of 80L is 2 px.
const FRESH_MIN_PX = 4
// Amounts are written beside the largest few only; one on every strike reads as none.
const FRESH_LABELS = 6
const FRESH_LABEL_PX = 14
// They are the largest among the strikes this near the money, not among those on
// screen: two charts of one underlying at different zooms then name the same ones.
const NEAR_STRIKES = 5

/** The strikes at the money and up to `each` either side; empty when ATM is unknown. */
export function strikesNearMoney(chain, atm, each = NEAR_STRIKES) {
  if (atm == null || !Number.isFinite(Number(atm))) return new Set()
  const strikes = (chain ?? []).map((r) => Number(r.strike)).filter(Number.isFinite).sort((a, b) => a - b)
  let at = 0
  strikes.forEach((k, i) => {
    if (Math.abs(k - atm) < Math.abs(strikes[at] - atm)) at = i
  })
  return new Set(strikes.slice(Math.max(0, at - each), at + each + 1))
}

/**
 * One beat for every OI Profile on the page. Changes are added up from when they
 * are first seen, so charts looking at different moments would split one burst
 * differently and show two amounts for the same strike.
 */
const LIVE_BEAT_MS = 2000
const beatListeners = new Set()
let beatTimer = null
function onLiveBeat(listener) {
  if (beatListeners.size === 0) {
    beatTimer = setInterval(() => {
      const now = Date.now()
      for (const each of [...beatListeners]) each(now)
    }, LIVE_BEAT_MS)
  }
  beatListeners.add(listener)
  return () => {
    if (beatListeners.delete(listener) && beatListeners.size === 0) clearInterval(beatTimer)
  }
}

/**
 * Which bars changed since the last look, kept in `book`.
 *
 * `news` holds the contracts whose feed sent a new open interest; null means a
 * fresh answer from the server, which speaks for every contract. A number that
 * moved for any other reason (a contract no longer streamed falls back to the
 * older polled figure as the chart is panned) is taken over silently: nothing
 * changed in the market. So is a strike seen for the first time.
 *
 * A change arriving while the last one is still marked adds to it, up to `holdMs`
 * from the first. Returns the changes found now, largest first.
 */
export function noteChanges(book, chain, news, now, holdMs) {
  const found = []
  const seen = new Set()
  for (const r of chain ?? []) {
    for (const [side, value, legs] of [['ce', Number(r.ce_oi) || 0, r.ce_legs], ['pe', Number(r.pe_oi) || 0, r.pe_legs]]) {
      const id = `${r.strike}|${side}`
      seen.add(id)
      const names = (Array.isArray(legs) ? legs : []).map((l) => String(l?.symbol).toUpperCase())
      const contracts = names.join(',')
      const was = book.get(id)
      // Other contracts on the same strike (the next expiry) are not a change.
      if (!was || was.contracts !== contracts) {
        book.set(id, { contracts, value, from: value, since: 0, at: 0 })
        continue
      }
      if (value === was.value) continue
      const real = news === null || names.some((n) => news.has(n))
      if (!real) {
        book.set(id, { contracts, value, from: value, since: 0, at: 0 })
        continue
      }
      const running = was.at > 0 && now - was.since < holdMs
      const next = { contracts, value, from: running ? was.from : was.value, since: running ? was.since : now, at: now, slideFrom: was.value }
      book.set(id, next)
      found.push({ strike: Number(r.strike), side, by: next.value - next.from })
    }
  }
  for (const id of book.keys()) if (!seen.has(id)) book.delete(id)
  return found.filter((f) => f.by !== 0).sort((a, b) => Math.abs(b.by) - Math.abs(a.by))
}

/** A change's place in its animation: how far the bar has slid (0 to 1) and how strongly it blinks. */
export function changeMotion(change, now, still = false) {
  const age = now - change.at
  if (still || age >= BLINK_MS) return { slid: 1, blink: 0 }
  const t = Math.min(1, Math.max(0, age) / SLIDE_MS)
  // Three slow blinks: enough to catch the eye, well under what can hurt it.
  return { slid: 1 - (1 - t) ** 3, blink: Math.abs(Math.sin((Math.PI * age) / (BLINK_MS / 3))) }
}

/**
 * Live open interest, one store for every OI Profile on the page. A large chain
 * streams only the strikes around each chart's own screen; kept apart, a far
 * strike was live on one chart and minutes old on the other. Each entry lives
 * while some chart streams the contract.
 */
const liveOi = new Map()
const liveHolders = new Map()
const liveListeners = new Set()

function holdLive(symbol) {
  const key = String(symbol).toUpperCase()
  liveHolders.set(key, (liveHolders.get(key) ?? 0) + 1)
}

function dropLive(symbol) {
  const key = String(symbol).toUpperCase()
  const left = (liveHolders.get(key) ?? 1) - 1
  if (left > 0) {
    liveHolders.set(key, left)
    return
  }
  liveHolders.delete(key)
  if (liveOi.delete(key)) for (const each of liveListeners) each(key, false)
}

function onLiveTick(tick) {
  const oi = Number(tick?.data?.oi)
  // A 0 is "not carried" on some brokers, so it must not replace the
  // last good value; the next answer does that if the feed stops.
  if (!(oi > 0)) return
  // When OI last arrived, not when this tick did: the host merges
  // ticks, so a price-only tick re-sends the old OI and must not keep
  // it fresh. An older host without the stamp falls back to now.
  const at = Number(tick.data.oi_updated_at) || Date.now()
  const key = String(tick.symbol).toUpperCase()
  const prev = liveOi.get(key)
  const traded = Number(tick.data.last_trade_time) || undefined
  // Kept although it is not shown, so the day's first trade is marked as a change.
  liveOi.set(key, { oi, at, traded })
  const firstTrade = lastTradedBeforeToday(prev?.traded) && !lastTradedBeforeToday(traded)
  // The first tick of a contract only brings the polled number up to date.
  if (prev?.oi !== oi || firstTrade) for (const each of liveListeners) each(key, prev !== undefined)
}

export default function ({ registerIndicator, nulls, subscribeQuotes }) {
  registerIndicator({
    id: 'oi-profile-live',
    name: 'OI Profile',
    category: 'Custom',
    placement: 'onchart',
    // The chain as it stands now, not a series over time: no Timeframe row.
    noTimeframe: true,

    inputs: [
      { key: 'underlying', type: 'text', label: 'Underlying', default: '', group: 'Instrument' },
      {
        key: 'exchange', type: 'select', label: 'Exchange', default: 'auto', group: 'Instrument',
        options: [
          { label: 'Auto', value: 'auto' },
          { label: 'NFO', value: 'NFO' },
          { label: 'BFO', value: 'BFO' },
          { label: 'MCX', value: 'MCX' },
        ],
      },
      { key: 'expiries', type: 'number', label: 'Expiries To Combine', default: 1, min: 1, max: 6, step: 1, group: 'Instrument' },
      { key: 'expiryDate', type: 'expiries', label: 'Expiry Used', default: '', group: 'Instrument' },
      {
        key: 'mode', type: 'select', label: 'Mode', default: 'oi', group: 'Display',
        tooltip: 'Both shows open interest and its change since yesterday side by side, each on its own scale.',
        options: [
          { label: 'Open Interest', value: 'oi' },
          { label: 'Change in OI (Daily)', value: 'change' },
          { label: 'Both, side by side', value: 'both' },
        ],
      },
      {
        key: 'colors', type: 'select', label: 'Colours', default: 'calls-red', group: 'Display',
        options: [
          { label: 'Calls red, Puts green', value: 'calls-red' },
          { label: 'Calls green, Puts red', value: 'openalgo' },
        ],
      },
      {
        key: 'strikes', type: 'select', label: 'Strikes Around ATM', default: '25', group: 'Instrument',
        options: [
          { label: '5', value: '5' },
          { label: '10', value: '10' },
          { label: '25', value: '25' },
          { label: '50', value: '50' },
        ],
      },
      {
        key: 'outline', type: 'boolean', label: 'Previous Session Outline', default: true, group: 'Display',
        // Drawn over open interest bars only; a change bar has no previous total.
        // Said in words rather than greyed out: /trading's settings dialog does
        // not apply `activeWhen`.
        tooltip: "Yesterday's open interest outlined over today's bar. Open Interest and Both only.",
      },
      { key: 'maxPain', type: 'boolean', label: 'Max Pain Marker', default: true, group: 'Display',
        tooltip: "Over the whole chain on NSE: the strikes shown at live open interest, the rest at the previous session's close. Elsewhere, over the strikes fetched." },
      {
        key: 'walls', type: 'boolean', label: 'Support And Resistance Walls', default: true, group: 'Display',
        tooltip: 'Marks the strike at or below the at-the-money one holding the most put open interest (support) and the one at or above it holding the most call open interest (resistance).',
      },
      { key: 'barWidth', type: 'number', label: 'Max Bar Width (px)', default: 140, min: 20, max: 400, step: 10, group: 'Display' },
      { key: 'opacity', type: 'number', label: 'Bar Opacity (%)', default: 55, min: 10, max: 100, step: 5, group: 'Display' },
      { key: 'refreshSeconds', type: 'number', label: 'Refresh (seconds)', default: 180, min: 60, max: 900, step: 30, group: 'Display' },
      { key: 'highlight', type: 'boolean', label: 'Highlight Changes', default: true, group: 'Changes',
        tooltip: 'When open interest changes, the bar slides and blinks. Solid blue is what was added, hollow blue what was closed.' },
      { key: 'highlightSeconds', type: 'number', label: 'Keep Highlight For (seconds)', default: 30, min: 5, max: 300, step: 5, group: 'Changes' },
      // Saved charts hold the switch under the name it had when this was one line of text.
      { key: 'statusLine', type: 'boolean', label: 'Information Table', default: true, group: 'Table',
        tooltip: 'Put/call ratio, the change since yesterday, support, resistance, max pain, the biggest change, and when the bars were last refreshed.' },
      {
        key: 'tablePosition', type: 'select', label: 'Table Position', default: 'top-left', group: 'Table',
        tooltip: "Right places sit beside the bars, and top ones under the chart's own text.",
        options: ['Top', 'Middle', 'Bottom'].flatMap((row) =>
          ['Left', 'Center', 'Right'].map((side) => ({ label: `${row} ${side}`, value: `${row}-${side}`.toLowerCase() }))
        ),
      },
    ],

    // Required by the contract (at least one plot); the real drawing is the
    // addPrimitive() overlay below, so this stays invisible.
    plots: [{ key: 'ph', type: 'line', title: 'OI Profile', style: { visible: false } }],

    calc(bars) {
      return { ph: nulls(new Array(bars.length).fill(NaN)) }
    },

    attach(ctx) {
      let cancelled = false
      let timer = null
      let csrfToken = null
      // What the primitive actually reads each frame. Updated by the poller,
      // read fresh on every draw() call — no recompute plumbing needed.
      // `mode` is what the user asked for; `valueMode` is what the numbers on
      // screen actually are. They differ for the second or two between the
      // fast open-interest answer and the slower change answer.
      const state = {
        droppedPicks: null,
        chain: null,
        mode: 'oi',
        valueMode: 'oi',
        hasChange: false,
        maxPain: null,
        beyond: null,
        marketOpen: true,
        // The session the change columns belong to (YYYY-MM-DD), from the
        // backend; null when it did not say.
        changeSession: null,
        // Set from the backend: some legs' previous-session OI is still being
        // fetched, so the change columns are incomplete and the next beat
        // should come soon rather than in three minutes.
        changePending: false,
        // What the table says. `updatedAt` is when the last chain landed;
        // `problem` is why the latest attempt did not, or null when it did.
        updatedAt: 0,
        problem: null,
        loadingFor: '',
        // Set from each answer. `nearestPrefix` names the nearest expiry's
        // contracts (NIFTY22SEP26) when several expiries are combined, so max
        // pain can be taken over that expiry alone; null for a single expiry.
        nearestPrefix: null,
        nearestExpiry: '',
        expiryCount: 1, // how many are added up, whatever "Expiries To Combine" says
        optionsExchange: '',
        atmStrike: null,
        walls: { support: null, resistance: null },
        // The largest change of the last refresh that had one, for the table.
        lastChange: null,
      }

      // Changes in open interest, and the frames that show them.
      const changes = new Map()
      let newsFrom = new Set()
      let repaint = null
      let frame = 0
      let highlightTimer = null
      const holdMs = () => Math.max(5, Math.min(300, Number(ctx.settings().highlightSeconds) || 30)) * 1000
      const stillPreferred = () => globalThis.matchMedia?.('(prefers-reduced-motion: reduce)')?.matches === true
      const forgetChanges = () => {
        changes.clear()
        newsFrom = new Set()
        state.lastChange = null
      }
      const changeOf = (strike, side, now) => {
        const c = changes.get(`${strike}|${side}`)
        return c && c.at > 0 && now - c.at < holdMs() && c.value !== c.from ? c : null
      }
      // Frames only while something moves; then one more when the marks are due to go.
      const animate = () => {
        if (cancelled || frame || typeof requestAnimationFrame !== 'function') return
        const until = Date.now() + BLINK_MS
        const step = () => {
          frame = 0
          if (cancelled) return
          repaint?.()
          if (Date.now() < until && !stillPreferred()) frame = requestAnimationFrame(step)
        }
        frame = requestAnimationFrame(step)
      }
      const look = (fromServer, now) => {
        // Nobody sees a hidden tab: the change is shown when the trader is back.
        if (document.hidden || !state.chain) return
        const found = noteChanges(changes, state.chain, fromServer ? null : newsFrom, now, holdMs())
        newsFrom = new Set()
        if (!found.length || ctx.settings().highlight === false) return
        state.lastChange = { ...found[0], at: now }
        animate()
        if (highlightTimer) clearTimeout(highlightTimer)
        highlightTimer = setTimeout(() => repaint?.(), holdMs() + 50)
      }

      // Where every bar lands this frame. draw() paints from it and hitTest()
      // reads the same numbers, so the row the tooltip names is the row under
      // the cursor rather than a second, slightly different, calculation.
      const layout = (rc, settings) => {
        const chain = state.chain
        if (!Array.isArray(chain) || chain.length === 0) return null

        const rightEdge = rc.plotWidth
        const paneHeight = rc.plotHeight

        // Only strikes whose price is on screen are worth a rectangle. A
        // zoomed-in chart then draws a handful of rows instead of forty.
        const rows = []
        for (const s of chain) {
          const strike = Number(s.strike)
          if (!Number.isFinite(strike)) continue
          const y = rc.priceScale.priceToY(strike)
          if (y == null || Number.isNaN(y) || y < -20 || y > paneHeight + 20) continue
          const ceOi = Number(s.ce_oi) || 0
          const peOi = Number(s.pe_oi) || 0
          const ceChg = Number(s.ce_oi_change) || 0
          const peChg = Number(s.pe_oi_change) || 0
          rows.push({
            strike,
            y,
            ceOi,
            peOi,
            ceChg,
            peChg,
            // Whether the change is known at all. The server sends 0 for a
            // strike none of whose contracts has yesterday's OI yet (`base`
            // null), which read as "no change": the tooltip said
            // "Call Chg: 0 (0.0%)" on CRUDEOIL while it was still loading.
            ceKnown: changeKnown(s.ce_legs),
            peKnown: changeKnown(s.pe_legs),
            // What the strike carried into the day: the total less what
            // changed during it.
            cePrev: ceOi - ceChg,
            pePrev: peOi - peChg,
          })
        }
        if (rows.length === 0) return null
        rows.sort((a, b) => a.y - b.y)

        // One column per thing shown, each on its own scale: a change of 2L
        // next to a total of 80L would be a sliver on a shared one. Both puts
        // the open interest at the right edge, where the single view has it,
        // and the change in a column of its own to its left.
        const { width, gap } = columnWidths(rc, settings, state.valueMode)
        const column = (kind, right) => {
          const ce = kind === 'oi' ? 'ceOi' : 'ceChg'
          const pe = kind === 'oi' ? 'peOi' : 'peChg'
          // Change in OI is signed, so the scale spans both sides of zero and
          // the origin moves inward. Without this an unwind and a build draw
          // the same bar.
          let maxVal = 0
          let minVal = 0
          // The dashed outline is yesterday's open interest on the same scale,
          // so it counts toward the width too. Scaled to today's alone, a
          // strike that has unwound since drew its outline past the column:
          // into the change column in Both (seen on CRUDEOIL 9000), into the
          // candles otherwise.
          const outlined = kind === 'oi' && settings.outline !== false && state.hasChange
          for (const r of rows) {
            maxVal = Math.max(maxVal, r[ce], r[pe])
            minVal = Math.min(minVal, r[ce], r[pe])
            if (outlined) {
              if (r.ceKnown) maxVal = Math.max(maxVal, r.cePrev)
              if (r.peKnown) maxVal = Math.max(maxVal, r.pePrev)
            }
          }
          const scale = width / (maxVal - minVal || 1)
          return { kind, ce, pe, right, width, scale, originX: right - Math.abs(minVal) * scale, minVal }
        }
        const columns =
          state.valueMode === 'both'
            ? [column('change', rightEdge - width - gap), column('oi', rightEdge)]
            : [column(state.valueMode === 'oi' ? 'oi' : 'change', rightEdge)]

        // Row height follows how many strikes share the pane, so rows never
        // merge into a smear when the chart is zoomed out.
        const halfPx = rowHalfHeight(rows)
        const left = columns[0].right - width
        return { rows, halfPx, columns, rightEdge, left, totalWidth: rightEdge - left }
      }

      // The strike whose pair of bars straddles this y, or null.
      const rowAt = (geom, y) =>
        geom.rows.find((r) => y >= r.y - geom.halfPx && y <= r.y + geom.halfPx) ?? null

      // Where the cursor was when the chart last hit-tested us. Only read
      // while `rc.hoverId` says the pointer is still on one of our rows, so
      // it cannot go stale: the chart clears hoverId when the pointer leaves.
      let hoverPoint = null

      // The strikes the last frame actually drew, lowest and highest. The live
      // feed streams the legs around these rather than the whole chain.
      let visibleRange = null

      // What the table says, written for a trader and most important first: a short pane drops
      // the end. Rows are { label, value, color }, or { note } for a sentence. Every failure
      // used to be silent, so a profile that could not load looked the same as one with
      // nothing to show.
      const tableRows = (settings, scheme) => {
        const p = state.problem
        const chain = Array.isArray(state.chain) ? state.chain : []
        const rows = [{ label: 'OI Profile', value: state.updatedAt ? `Updated ${clockTime(state.updatedAt, ctx.timezone?.())}` : '' }]
        const note = (text) => rows.push({ note: text })
        if (p?.kind === 'no-expiries') {
          note(`No option expiries found for ${p.underlying}. Check the Underlying and Exchange settings.`)
          return rows
        }
        if (p?.kind === 'failed') {
          note(chain.length ? 'The last refresh failed; retrying.' : `Could not load ${p.underlying}; retrying.`)
        }
        if (!chain.length) {
          if (p) return rows
          if (!state.loadingFor) return []
          note(`Loading ${state.loadingFor}`)
          return rows
        }
        // A saved Expiry Used that has stopped trading: say what stands in.
        const swap = state.droppedPicks
        if (swap) note(`Expiry Used ${swap.dropped.join(', ')} no longer trades; showing ${swap.shown}`)
        // Change mode with no change columns yet shows totals for now; say so
        // rather than let them pass for the change.
        if (state.mode !== 'oi' && (state.changePending || !state.hasChange)) note('Change still loading')
        if (!state.marketOpen) note('Market closed')
        // Put/call ratio over every strike fetched, the one number most readers look for first.
        const total = (key) => chain.reduce((sum, r) => sum + (Number(r[key]) || 0), 0)
        const ce = total('ce_oi')
        if (ce > 0) rows.push({ label: 'PCR', value: (total('pe_oi') / ce).toFixed(2) })
        // The session's build-up: what was added since the session before it,
        // calls against puts, named by that session (changeLabel). Only once
        // the change is in; a part-loaded change would read as a direction it
        // is not.
        const signed = (v) => `${v > 0 ? '+' : ''}${formatLakh(v)}`
        const sum = state.hasChange && !state.changePending ? changeSummary(chain) : null
        if (sum && (sum.ce || sum.pe)) {
          const day = changeLabel(state.changeSession)
          rows.push({ label: `${day} calls`, value: signed(sum.ce), color: scheme.ce })
          rows.push({ label: `${day} puts`, value: signed(sum.pe), color: scheme.pe })
          if (sum.ratio != null) rows.push({ label: 'Change PCR', value: sum.ratio.toFixed(2) })
        }
        const { support, resistance } = state.walls
        if (settings.walls !== false && (support != null || resistance != null)) {
          rows.push({ label: 'Support', value: String(support ?? '-'), color: scheme.pe })
          rows.push({ label: 'Resistance', value: String(resistance ?? '-'), color: scheme.ce })
        }
        // In words as well as the marker: the marker sits on its strike's row, which is often
        // above or below the visible prices (M&M at 2830 with max pain at 2900 drew nothing at
        // all), and then nothing on screen said where it was.
        if (settings.maxPain !== false && state.maxPain != null) {
          const which = state.nearestPrefix ? ` (${state.nearestExpiry})` : ''
          rows.push({ label: 'Max Pain', value: `${state.maxPain}${which}`, color: MAX_PAIN_COLOR })
        }
        const last = state.lastChange
        if (last && settings.highlight !== false) {
          rows.push({ label: 'Biggest change', value: clockTime(last.at, ctx.timezone?.()) })
          rows.push({ label: `${last.strike} ${last.side === 'ce' ? 'Call' : 'Put'}`, value: signed(last.by), color: FRESH_COLOR })
        }
        // What the figures above cover. Option analytics screens commonly cover ATM +-10 and
        // this one Strikes Around ATM (25 by default), so the two read 1.22 and 1.34 on the
        // same NIFTY chain and both are right; Writer Trend's narrower window can name a
        // nearer resistance. Combined expiries are summed into one ratio.
        rows.push({ label: 'Strikes', value: `ATM ±${Math.max(1, Math.floor(Number(settings.strikes) || 25))}` })
        if (state.nearestPrefix) rows.push({ label: 'Expiries', value: String(state.expiryCount) })
        return rows
      }

      /** Draws the table `room` clear of the bars. Returns its box, or null when there is nothing to say. */
      const drawTable = (canvasCtx, rc, dpr, settings, room) => {
        const scheme = COLOR_SCHEMES[settings.colors] ?? COLOR_SCHEMES['calls-red']
        const rows = tableRows(settings, scheme)
        if (!rows.length) return null
        const font = (bold) => `${bold ? 'bold ' : ''}${10 * dpr}px ui-sans-serif, system-ui, sans-serif`
        canvasCtx.save()
        canvasCtx.font = font(true)
        const measure = (text) => canvasCtx.measureText(text).width / dpr
        const inner = Math.ceil(Math.max(TABLE_MIN_PX, ...rows.map((r) => (r.note ? 0 : measure(r.label) + 14 + measure(r.value)))))
        const lines = rows.flatMap((r) => (r.note ? wrapped(r.note, inner, measure).map((note, k) => ({ note, more: k > 0 })) : [r]))
        // Left of the bars, not over them, and left of whatever else is pinned to the edge:
        // Writer Flow's streaks ("Call buy 14m" was unreadable under this at 1366 px,
        // 23-Nov-2026) and Option Levels' strikes.
        const bars = columnWidths(rc, settings, state.valueMode).total + room
        const pinned = rightEdgeHeld(canvasCtx, rc) + rightLabelsHeld(canvasCtx) + EDGE_GAP_PX
        const box = tableSpot(settings.tablePosition, inner + TABLE_PAD_PX * 2, lines.length, {
          width: rc.plotWidth,
          height: rc.plotHeight,
          right: rc.plotWidth - Math.max(bars, pinned),
          legendBottom: primitive.legendBottom?.() ?? LEGEND_BOTTOM_PX,
        })
        canvasCtx.globalAlpha = 1
        canvasCtx.fillStyle = TABLE_BG
        canvasCtx.beginPath()
        canvasCtx.roundRect(box.x * dpr, box.y * dpr, box.w * dpr, box.h * dpr, 4 * dpr)
        canvasCtx.fill()
        canvasCtx.textBaseline = 'middle'
        const left = box.x + TABLE_PAD_PX
        const right = box.x + box.w - TABLE_PAD_PX
        lines.slice(0, box.shown).forEach((r, i) => {
          const top = box.y + TABLE_PAD_PX / 2 + i * TABLE_ROW_PX
          if (i > 0 && !r.more) {
            canvasCtx.fillStyle = TABLE_RULE
            canvasCtx.fillRect(left * dpr, top * dpr, (right - left) * dpr, Math.max(1, dpr / 2))
          }
          const middle = (top + TABLE_ROW_PX / 2 + 0.5) * dpr
          if (r.note) {
            canvasCtx.font = font(false)
            canvasCtx.fillStyle = MAX_PAIN_COLOR
            canvasCtx.fillText(r.note, left * dpr, middle)
            return
          }
          canvasCtx.font = font(i === 0)
          canvasCtx.fillStyle = i === 0 ? TOOLTIP_FG : TABLE_LABEL
          canvasCtx.fillText(r.label, left * dpr, middle)
          canvasCtx.font = font(i > 0)
          canvasCtx.fillStyle = r.color ?? TOOLTIP_FG
          canvasCtx.fillText(r.value, (right - measure(r.value)) * dpr, middle)
        })
        canvasCtx.restore()
        return box
      }

      // This instance's hold on the pane's right edge (holdRightEdge).
      const edgeOwner = {}
      let edgeCanvas = null

      const primitive = {
        attached(host) {
          repaint = () => host.requestUpdate()
        },

        zOrder() {
          return 'top'
        },

        // Hovering a strike names it, as OI profiles on option analytics tools do. The
        // chart owns hover state - it calls this as the pointer moves and
        // reports the winner back on `rc.hoverId` - so there is no listener
        // to add and nothing to clean up when the pointer leaves.
        hitTest(x, y, rc) {
          const geom = layout(rc, ctx.settings())
          if (!geom) return null
          // Only over the bars themselves, not the whole width of the pane.
          if (x < geom.left || x > geom.rightEdge) return null
          const row = rowAt(geom, y)
          if (!row) return null
          hoverPoint = { x, y }
          return {
            externalId: `${HOVER_ID}${row.strike}`,
            zOrder: 'top',
            // Honest distance, so a price line actually under the cursor
            // still wins the pick instead of being swallowed by the profile.
            distance: Math.abs(y - row.y),
          }
        },

        draw(canvasCtx, rc) {
          // Hold the strip beside the price axis, for as long as there are
          // bars to draw in it, so Writer Flow draws to its left.
          if (edgeCanvas !== canvasCtx) {
            if (edgeCanvas) releaseRightEdge(edgeCanvas, edgeOwner)
            edgeCanvas = canvasCtx
            holdRightEdge(canvasCtx, edgeOwner, (frame) =>
              Array.isArray(state.chain) && state.chain.length
                ? columnWidths(frame, ctx.settings(), state.valueMode).total + EDGE_GAP_PX
                : 0
            )
          }
          // The canvas is sized in device pixels while the scales answer in
          // CSS pixels, so every coordinate is worked out in CSS pixels and
          // multiplied by `dpr` at the moment it is painted. Skip that and the
          // whole profile lands at half scale in the top-left on a retina
          // screen, which is exactly what it looks like: drawn, but nowhere
          // near the price it belongs to.
          const dpr = rc.dpr || 1
          keepLatestClear(rc, rightEdgeHeld(canvasCtx, rc))
          // Read at paint time, so flipping the scheme repaints immediately
          // instead of waiting for the next poll.
          const settings = ctx.settings()

          const geom = layout(rc, settings)
          // On rows too thin to hold two amounts a call's and a put's share a line.
          const amounts = settings.highlight === false ? 0 : geom && geom.halfPx < FRESH_LABEL_PX / 2 ? 2 : 1
          // Painted before the early return below: an empty profile is exactly
          // when the reader most needs to be told why.
          const table = settings.statusLine === false ? null : drawTable(canvasCtx, rc, dpr, settings, amounts * AMOUNT_ROOM_PX || EDGE_GAP_PX)

          const chain = state.chain
          if (!geom) return
          const scheme = COLOR_SCHEMES[settings.colors] ?? COLOR_SCHEMES['calls-red']
          const { rows, halfPx, columns, rightEdge, left } = geom
          let lo = Infinity
          let hi = -Infinity
          for (const r of rows) {
            lo = Math.min(lo, r.strike)
            hi = Math.max(hi, r.strike)
          }
          visibleRange = { lo, hi }
          const both = columns.length > 1

          canvasCtx.save()
          // Read live, so dragging the slider repaints on the next frame.
          const barAlpha = Math.min(1, Math.max(0.1, (Number(settings.opacity) || 55) / 100))
          const now = Date.now()
          const still = stillPreferred()
          const freshLabels = []
          for (const col of columns) {
            canvasCtx.globalAlpha = barAlpha
            const bar = (value, top, color) => {
              const width = value * col.scale
              if (Math.abs(width) < 0.5) return
              canvasCtx.beginPath()
              canvasCtx.fillStyle = color
              canvasCtx.fillRect(
                (width >= 0 ? col.originX - width : col.originX) * dpr,
                top * dpr,
                Math.abs(width) * dpr,
                Math.max(1, halfPx - 1) * dpr
              )
              canvasCtx.closePath()
            }
            const edge = (value) => Math.max(col.right - col.width, Math.min(col.right, col.originX - value * col.scale))
            for (const r of rows) {
              for (const [side, key, top, color] of [['ce', col.ce, r.y - halfPx, scheme.ce], ['pe', col.pe, r.y + 1, scheme.pe]]) {
                const change = settings.highlight === false ? null : changeOf(r.strike, side, now)
                if (!change) {
                  bar(r[key], top, color)
                  continue
                }
                const { slid, blink } = changeMotion(change, now, still)
                const value = r[key] - (change.value - change.slideFrom) * (1 - slid)
                canvasCtx.globalAlpha = barAlpha + (1 - barAlpha) * blink
                bar(value, top, color)
                // From where the bar ended before the change to where it ends now.
                const by = change.value - change.from
                const before = edge(r[key] - by)
                const to = edge(value)
                let x = Math.min(before, to)
                let w = Math.abs(before - to)
                if (w < FRESH_MIN_PX) {
                  // Inside the bar's end for an addition, just past it for a closing.
                  x = by > 0 ? to : to - FRESH_MIN_PX
                  w = FRESH_MIN_PX
                }
                const h = Math.max(1, halfPx - 1)
                canvasCtx.globalAlpha = 1
                if (by > 0) {
                  canvasCtx.fillStyle = FRESH_COLOR
                  canvasCtx.fillRect(x * dpr, top * dpr, w * dpr, h * dpr)
                } else {
                  canvasCtx.strokeStyle = FRESH_COLOR
                  canvasCtx.lineWidth = Math.max(1, 1.5 * dpr)
                  canvasCtx.strokeRect(x * dpr, top * dpr, w * dpr, h * dpr)
                }
                // Once a strike: beside the outer column, so it never covers the inner one. The
                // call's amount sits over the strike and the put's under it, so the two share a
                // line only on rows too thin to hold them.
                if (col === columns[0]) {
                  const middle = top + h / 2
                  const half = halfPx < FRESH_LABEL_PX / 2 ? 0 : FRESH_LABEL_PX / 2
                  const y = side === 'ce' ? Math.min(middle, r.y - half) : Math.max(middle, r.y + half)
                  freshLabels.push({ by, x, y, strike: r.strike, side })
                }
                canvasCtx.globalAlpha = barAlpha
              }
            }

            // Yesterday's open interest, outlined over today's bar: the gap
            // between the two edges is the day's build or unwind, without
            // having to switch the view to read it. Only on an open interest
            // column - on a change scale there is no such thing as a previous
            // total.
            if (col.kind === 'oi' && settings.outline !== false && state.hasChange) {
              canvasCtx.globalAlpha = 0.9
              canvasCtx.strokeStyle = OUTLINE_COLOR
              canvasCtx.lineWidth = Math.max(1, dpr)
              canvasCtx.setLineDash([3 * dpr, 2 * dpr])
              const outline = (value, top) => {
                const width = value * col.scale
                if (Math.abs(width) < 1.5) return
                canvasCtx.strokeRect(
                  (width >= 0 ? col.originX - width : col.originX) * dpr,
                  top * dpr,
                  Math.abs(width) * dpr,
                  Math.max(1, halfPx - 1) * dpr
                )
              }
              for (const r of rows) {
                // An unknown previous total would outline today's own bar.
                if (r.ceKnown) outline(r.cePrev, r.y - halfPx)
                if (r.peKnown) outline(r.pePrev, r.y + 1)
              }
              canvasCtx.setLineDash([])
            }

            // The zero rule, drawn only when something is negative.
            if (col.minVal < 0) {
              canvasCtx.globalAlpha = 0.5
              canvasCtx.lineWidth = dpr
              canvasCtx.beginPath()
              canvasCtx.moveTo(col.originX * dpr, (rows[0].y - halfPx * 2) * dpr)
              canvasCtx.lineTo(col.originX * dpr, (rows[rows.length - 1].y + halfPx * 2) * dpr)
              canvasCtx.strokeStyle = ZERO_LINE_COLOR
              canvasCtx.stroke()
              canvasCtx.closePath()
            }
          }

          const bold = `bold ${10 * dpr}px ui-sans-serif, system-ui, sans-serif`
          const plain = `${10 * dpr}px ui-sans-serif, system-ui, sans-serif`
          const strikeYs = rows.map((r) => r.y)

          // Two columns on two scales need naming, or a short change bar
          // reads as a small open interest.
          canvasCtx.font = plain
          const captions = !both ? [] : columns.map((col) => {
            const text = col.kind === 'oi' ? 'Open Interest' : 'Change in OI'
            const w = canvasCtx.measureText(text).width / dpr + 8
            return { text, x: col.right - col.width / 2 - w / 2, y: captionTop(strikeYs, halfPx, rc.plotHeight), w, h: CAPTION_PX }
          })
          const drawn = table ? [table, ...captions] : captions

          // The levels this pane shows, and where their names go.
          const levels = [
            ...(settings.walls === false ? [] : [
              { strike: state.walls.support, name: 'Support', color: scheme.pe, font: bold, above: false },
              { strike: state.walls.resistance, name: 'Resistance', color: scheme.ce, font: bold, above: false },
            ]),
            // With expiries combined, say which one max pain is for: it is the
            // nearest expiry's, not the summed bars'.
            ...(settings.maxPain === false ? [] : [
              { strike: state.maxPain, name: 'Max Pain', note: state.nearestPrefix ? ` (${state.nearestExpiry})` : '', color: MAX_PAIN_COLOR, font: plain, above: true, dashed: true },
            ]),
          ].flatMap((l) => {
            const row = l.strike == null ? null : rows.find((r) => r.strike === l.strike)
            if (!row) return []
            const text = `${l.name} ${l.strike}${l.note ?? ''}`
            canvasCtx.font = l.font
            return [{ ...l, y: row.y, text, w: canvasCtx.measureText(text).width / dpr + 4 }]
          })
          const levelBoxes = placeLabels(levels, {
            left,
            right: rightEdge,
            height: rc.plotHeight,
            half: halfPx,
            rows: strikeYs,
            taken: drawn,
            beside: table ? null : Math.min(left, rc.plotWidth - rightEdgeHeld(canvasCtx, rc, edgeOwner)),
          })

          // The amounts of the largest changes near the money. Scrolled to where
          // none of those strikes are, the largest on screen instead.
          if (freshLabels.length) {
            const near = strikesNearMoney(chain, state.atmStrike)
            const largest = []
            for (const r of chain) {
              if (!near.has(Number(r.strike))) continue
              for (const side of ['ce', 'pe']) {
                const change = changeOf(Number(r.strike), side, now)
                if (change) largest.push({ id: `${r.strike}|${side}`, by: Math.abs(change.value - change.from) })
              }
            }
            largest.sort((a, b) => b.by - a.by)
            const named = new Set(largest.slice(0, FRESH_LABELS).map((l) => l.id))
            const shown = rows.some((r) => near.has(r.strike))
              ? freshLabels.filter((l) => named.has(`${l.strike}|${l.side}`))
              : freshLabels
            shown.sort((a, b) => Math.abs(b.by) - Math.abs(a.by))
            canvasCtx.globalAlpha = 1
            canvasCtx.font = `bold ${10 * dpr}px ui-sans-serif, system-ui, sans-serif`
            canvasCtx.textBaseline = 'middle'
            // On thin rows an amount steps left of one already there instead of
            // being dropped; C and P say whose it is once two share a line.
            const taken = [...drawn, ...levelBoxes.filter(Boolean)]
            for (const l of shown.slice(0, FRESH_LABELS)) {
              const text = `${l.side === 'ce' ? 'C' : 'P'} ${l.by > 0 ? '+' : ''}${formatLakh(l.by)}`
              const w = canvasCtx.measureText(text).width / dpr + 8
              const box = { x: l.x - w - 4, y: l.y - FRESH_LABEL_PX / 2, w, h: FRESH_LABEL_PX }
              // A pane too narrow to hold it left of the table has it over the table's edge.
              const at = [clearOf(box, taken), clearOf(box, taken.filter((t) => t !== table))].find((b) => b.x >= 0)
              if (!at) continue
              taken.push(at)
              const { x } = at
              canvasCtx.fillStyle = FRESH_COLOR
              canvasCtx.beginPath()
              canvasCtx.roundRect(x * dpr, box.y * dpr, w * dpr, box.h * dpr, 3 * dpr)
              canvasCtx.fill()
              canvasCtx.fillStyle = TOOLTIP_FG
              canvasCtx.fillText(text, (x + 4) * dpr, l.y * dpr)
            }
          }

          canvasCtx.font = plain
          canvasCtx.textBaseline = 'middle'
          for (const { text, x, y, w, h } of captions) {
            canvasCtx.globalAlpha = 0.85
            canvasCtx.fillStyle = TOOLTIP_BG
            canvasCtx.beginPath()
            canvasCtx.roundRect(x * dpr, y * dpr, w * dpr, h * dpr, 4 * dpr)
            canvasCtx.fill()
            canvasCtx.globalAlpha = 1
            canvasCtx.fillStyle = TOOLTIP_FG
            canvasCtx.fillText(text, (x + 4) * dpr, (y + h / 2 + 0.5) * dpr)
          }

          // Support and resistance in the colours of the side holding them, and
          // max pain: where the most option value expires worthless, taken over the
          // whole chain and cached with it. Max pain's dashes go last, so they show
          // on a wall at the same strike. Lines first, so none crosses a name.
          for (const l of levels) {
            canvasCtx.globalAlpha = 0.95
            canvasCtx.strokeStyle = l.color
            canvasCtx.lineWidth = l.dashed ? Math.max(1, dpr) : Math.max(1.5, 1.5 * dpr)
            canvasCtx.setLineDash(l.dashed ? [5 * dpr, 3 * dpr] : [])
            canvasCtx.beginPath()
            canvasCtx.moveTo(left * dpr, l.y * dpr)
            canvasCtx.lineTo(rightEdge * dpr, l.y * dpr)
            canvasCtx.stroke()
          }
          canvasCtx.setLineDash([])
          levels.forEach((l, i) => {
            if (!levelBoxes[i]) return
            canvasCtx.font = l.font
            canvasCtx.fillStyle = l.color
            labelOnBacking(canvasCtx, l.text, levelBoxes[i].x + 2, levelBoxes[i].y, dpr)
          })

          // The hovered strike, named. `rc.hoverId` is the chart's own pick,
          // so this appears and disappears with the pointer without the
          // indicator tracking it.
          const hoveredStrike =
            typeof rc.hoverId === 'string' && rc.hoverId.startsWith(HOVER_ID)
              ? Number(rc.hoverId.slice(HOVER_ID.length))
              : null
          const hoveredRow =
            hoveredStrike != null && hoverPoint
              ? rows.find((r) => r.strike === hoveredStrike)
              : null
          if (hoveredRow) {
            // Named for what the bars currently are. Showing "Chg" over totals
            // (or the reverse) is worse than showing nothing: the reader has
            // no way to tell it is wrong.
            const isChange = state.valueMode === 'change'
            // Said instead of a number for a side whose change is not known:
            // still being fetched, or (once the server has finished) not
            // available from the broker at all.
            const unknownChange = state.changePending ? 'loading' : 'not available'
            const lines = [
              { text: `Strike: ${hoveredRow.strike}`, color: null },
              {
                text: isChange
                  ? `Call OI Chg: ${hoveredRow.ceKnown ? formatLakh(hoveredRow.ceChg) : unknownChange}`
                  : `Call OI: ${formatLakh(hoveredRow.ceOi)}`,
                color: scheme.ce,
              },
              {
                text: isChange
                  ? `Put OI Chg: ${hoveredRow.peKnown ? formatLakh(hoveredRow.peChg) : unknownChange}`
                  : `Put OI: ${formatLakh(hoveredRow.peOi)}`,
                color: scheme.pe,
              },
            ]
            // The other half of the picture, so one hover answers both "how
            // much is there" and "how much of it is today's": the change (with
            // its size against what the strike carried in) under Open
            // Interest and Both, the totals under Change in OI, and the
            // strike's PCR.
            if (isChange) {
              lines.push({
                text: `Totals: Call ${formatLakh(hoveredRow.ceOi)}, Put ${formatLakh(hoveredRow.peOi)}`,
                color: null,
              })
            } else if (state.hasChange) {
              lines.push(
                {
                  text: `Call Chg: ${hoveredRow.ceKnown ? changeText(hoveredRow.ceOi, hoveredRow.cePrev) : unknownChange}`,
                  color: scheme.ce,
                },
                {
                  text: `Put Chg: ${hoveredRow.peKnown ? changeText(hoveredRow.peOi, hoveredRow.pePrev) : unknownChange}`,
                  color: scheme.pe,
                }
              )
            }
            if (hoveredRow.ceOi > 0) {
              lines.push({ text: `PCR: ${(hoveredRow.peOi / hoveredRow.ceOi).toFixed(2)}`, color: null })
            }

            canvasCtx.globalAlpha = 1
            const fontPx = 11
            canvasCtx.font = `${fontPx * dpr}px ui-sans-serif, system-ui, sans-serif`
            const padPx = 8
            const linePx = fontPx + 5
            const swatchPx = 8
            const textWidth = Math.max(
              ...lines.map((l) => canvasCtx.measureText(l.text).width / dpr)
            )
            const boxW = textWidth + padPx * 2 + swatchPx + 6
            const boxH = lines.length * linePx + padPx * 2 - 4

            // Sits to the left of the bars, where it covers the empty margin
            // rather than the profile the reader is pointing at. Clamped so
            // it cannot slide off the top or bottom of the pane.
            let boxX = Math.min(hoverPoint.x, left) - boxW - 10
            if (boxX < 4) boxX = Math.min(hoverPoint.x + 14, rightEdge - boxW - 4)
            const boxY = Math.max(4, Math.min(hoveredRow.y - boxH / 2, rc.plotHeight - boxH - 4))

            canvasCtx.fillStyle = TOOLTIP_BG
            canvasCtx.beginPath()
            canvasCtx.roundRect(boxX * dpr, boxY * dpr, boxW * dpr, boxH * dpr, 6 * dpr)
            canvasCtx.fill()

            canvasCtx.textBaseline = 'top'
            lines.forEach((line, i) => {
              const lineY = boxY + padPx - 2 + i * linePx
              let textX = boxX + padPx
              if (line.color) {
                canvasCtx.fillStyle = line.color
                canvasCtx.fillRect(
                  textX * dpr,
                  (lineY + 2) * dpr,
                  swatchPx * dpr,
                  swatchPx * dpr
                )
                textX += swatchPx + 6
              }
              canvasCtx.fillStyle = TOOLTIP_FG
              canvasCtx.fillText(line.text, textX * dpr, lineY * dpr)
            })
          }

          canvasCtx.restore()
        },
      }

      ctx.addPrimitive(primitive)

      let csrfPromise = null
      const getCsrfToken = async (forceRefresh) => {
        if (csrfToken && !forceRefresh) return csrfToken
        if (!csrfPromise || forceRefresh) {
          csrfPromise = fetch('/auth/csrf-token', { credentials: 'same-origin' })
            .then((res) => (res.ok ? res.json() : null))
            .then((body) => {
              csrfToken = body?.csrf_token ?? null
              // No token is not an answer to keep: ask again next time.
              if (!csrfToken) csrfPromise = null
              return csrfToken
            })
            .catch((err) => {
              // A network blip must not be cached. Kept, the rejected promise
              // was handed back on every later beat without a new request, so
              // one failed fetch stopped the profile until the page reloaded.
              csrfPromise = null
              throw err
            })
        }
        return csrfPromise
      }

      const postProfileData = async (payload, isRetry) => {
        const token = await getCsrfToken(!!isRetry)
        const res = await fetch('/oiprofile/api/profile-data', {
          method: 'POST',
          credentials: 'same-origin',
          headers: {
            'Content-Type': 'application/json',
            ...(token ? { 'X-CSRFToken': token } : {}),
          },
          body: JSON.stringify(payload),
        })
        if (res.status === 400 && !isRetry) return postProfileData(payload, true)
        return res
      }

      // Nearest-expiry lookups are cached per underlying+exchange+count so a
      // three-minute beat does not re-ask the symbol database every time. The
      // list does go stale - an expiry drops out of it the moment it expires -
      // so the cache is held for half an hour, not for the life of the page.
      const EXPIRY_CACHE_MS = 30 * 60 * 1000
      let expiryCacheKey = null
      let expiryCache = { exchange: '', expiries: [] }
      let expiryCachedAt = 0
      // The listed expiries a hand-picked Expiry Used is checked against.
      const listedCache = new Map()
      // The exchange Auto found an underlying's options on, so a hand-picked
      // expiry list for CRUDEOIL is asked of MCX rather than of NFO.
      const foundOn = new Map()

      // `expiryDate` is a comma-separated pick list, the way option analytics tools tick
      // its expiries. A single value is the old override and still works.
      // Answers { exchange, expiries }: on Auto the exchange is whichever one
      // actually lists options for the underlying.
      const resolveExpiries = async (settings, underlying) => {
        const preferred = resolveExchange(settings, underlying)
        const auto = isAutoExchange(settings)
        const picked = String(settings.expiryDate ?? '')
          .toUpperCase()
          .split(',')
          .map((e) => e.replace(/[^A-Z0-9]/g, ''))
          .filter(Boolean)
        const count = Math.min(6, Math.max(1, Math.floor(Number(settings.expiries) || 1)))
        if (picked.length) {
          const exchange = auto ? (foundOn.get(underlying) ?? preferred) : preferred
          const listKey = `${exchange}|${underlying}`
          let held = listedCache.get(listKey)
          if (!held || Date.now() - held.at >= EXPIRY_CACHE_MS) {
            let listed = null
            try {
              listed = await fetchListedExpiries(exchange, underlying)
            } catch {
              listed = null // unreachable: use the pick as it is, ask again next beat
            }
            if (listed !== null) {
              held = { at: Date.now(), listed }
              listedCache.set(listKey, held)
            }
          }
          return { exchange, ...pickedExpiries(picked, held ? held.listed : null, count) }
        }

        const key = `${auto ? 'AUTO' : preferred}|${underlying}|${count}`
        const fresh = Date.now() - expiryCachedAt < EXPIRY_CACHE_MS
        if (key !== expiryCacheKey || expiryCache.expiries.length === 0 || !fresh) {
          let answer = { exchange: preferred, expiries: [] }
          try {
            // Auto's first guess is only a guess: CRUDEOIL has no options on NFO
            // and used to draw nothing at all. One cheap symbol-database lookup
            // per exchange, and only when the guess came back empty.
            for (const exchange of [preferred, ...FNO_EXCHANGES.filter((e) => auto && e !== preferred)]) {
              const expiries = await fetchNearestExpiries(exchange, underlying, count)
              if (expiries.length > 0) {
                answer = { exchange, expiries }
                break
              }
            }
          } catch (error) {
            // A failed lookup is not "no expiries": the list in hand still
            // stands, and with none the load has failed.
            if (key !== expiryCacheKey || expiryCache.expiries.length === 0) throw error
          }
          if (answer.expiries.length > 0) foundOn.set(underlying, answer.exchange)
          // An empty answer for the instrument already on screen is far more
          // likely a lookup hiccup than expiries vanishing: keep the last good
          // list (and its age, so the next beat asks again) rather than blank
          // a chart that was right a moment ago.
          if (answer.expiries.length > 0 || key !== expiryCacheKey) {
            expiryCache = answer
            expiryCacheKey = key
            expiryCachedAt = Date.now()
          }
        }
        return expiryCache
      }

      // Only one chain request may be in flight, and only the newest one may
      // land: a user switching underlying while a slow change pass is running
      // would otherwise get the previous instrument's open interest painted
      // over the new one.
      let generation = 0
      let inFlight = false
      let lastFetchAt = 0

      // Everything derived from a chain is derived once, here, rather than on
      // every animation frame.
      // `meta` is what the answer is for: the nearest expiry's symbol prefix
      // when several expiries are combined (for max pain), else null. `at` is
      // when it came, which decides the live ticks it gives way to.
      const applyChain = (body, valueMode, hasChange, meta = {}, at = Date.now()) => {
        const chain = Array.isArray(body.oi_chain) ? body.oi_chain : null
        polledChain = chain
        state.valueMode = valueMode
        state.hasChange = hasChange
        state.marketOpen = body.market_open !== false
        state.opensAt = Number(body.opens_at) || 0
        const session = typeof body.change_session === 'string' ? body.change_session : null
        // Overnight the exchange settles every figure, which is no change in the
        // market: a new session's bars are not marked against the last one's.
        if (session && state.changeSession && session !== state.changeSession) forgetChanges()
        state.changeSession = session
        state.updatedAt = at
        state.problem = null
        state.nearestPrefix = meta.prefix ?? null
        state.nearestExpiry = meta.expiry ?? ''
        state.expiryCount = meta.count ?? 1
        state.optionsExchange = body.options_exchange ?? ''
        state.atmStrike = Number.isFinite(Number(body.atm_strike)) ? Number(body.atm_strike) : null
        state.beyond = Array.isArray(body.beyond_window?.rows) ? body.beyond_window.rows : null
        syncLive()
        redraw(true)
      }

      // Live open interest. Where the broker's feed carries `oi`, the ticks
      // keep the bars current between polls at no cost to the broker API, over
      // the page's one shared socket. A host without `subscribeQuotes`, or a
      // feed that never sends `oi`, leaves the polled numbers exactly as they were.
      let polledChain = null
      let liveDirty = false
      // One subscription per streamed leg, symbol -> unsubscribe, so a change
      // in which legs are wanted adds and drops only the difference.
      const liveSubs = new Map()
      let liveExchange = ''

      // At most this many legs stream at once. The broker feed is shared with
      // every chart and watchlist on the account (about 3,000 symbols per
      // broker), and the whole chain was up to 1,212 legs (50 strikes either
      // side, six expiries). A chain that fits streams whole, so its totals do
      // not depend on the zoom (one expiry at 25 strikes either side is 102);
      // otherwise the strikes near the money go first, then those on screen.
      const MAX_LIVE_LEGS = 160
      // Strikes beyond the visible edge still streamed, so a small pan does not
      // start with stale bars at the edge.
      const LIVE_MARGIN_STRIKES = 3

      const redraw = (fromServer = false, now = Date.now()) => {
        const chain = polledChain
        // The live OI of one leg, as the bars show it, else its polled OI.
        const legOi = (leg) => liveFigure(liveOi, leg.symbol, state.updatedAt, now) ?? (Number(leg.oi) || 0)
        state.chain = chain && liveOi.size ? overlayLiveOi(chain, liveOi, state.updatedAt, now).chain : chain
        if (state.chain) {
          const nearest = chain ? nearestExpiryRows(chain, state.nearestPrefix, legOi) : null
          state.maxPain = maxPainStrike(withBeyond(nearest ?? state.chain, state.beyond))
          state.walls = wallStrikes(state.chain, state.atmStrike)
        } else {
          state.maxPain = null
          state.walls = { support: null, resistance: null }
        }
        look(fromServer, now)
        ctx.requestRecompute()
      }

      const onLiveOi = (key, isNews) => {
        liveDirty = true
        if (isNews) newsFrom.add(key)
      }
      liveListeners.add(onLiveOi)

      const stopLive = () => {
        for (const [symbol, unsubscribe] of liveSubs) {
          unsubscribe()
          dropLive(symbol)
        }
        liveSubs.clear()
        liveExchange = ''
      }

      // The legs worth streaming: those of the strikes nearest the middle of
      // the screen (or ATM, before the first frame), out to the visible edges
      // plus a margin, capped at MAX_LIVE_LEGS.
      const wantedLegs = (chain) => {
        const rows = (chain ?? []).filter((r) => Number.isFinite(Number(r.strike)))
        if (rows.length === 0) return new Set()
        const strikes = rows.map((r) => Number(r.strike)).sort((a, b) => a - b)
        let step = Infinity
        for (let i = 1; i < strikes.length; i++) {
          const d = strikes[i] - strikes[i - 1]
          if (d > 0) step = Math.min(step, d)
        }
        if (!Number.isFinite(step)) step = 0
        let lo = -Infinity
        let hi = Infinity
        let centre
        if (visibleRange) {
          lo = visibleRange.lo - LIVE_MARGIN_STRIKES * step
          hi = visibleRange.hi + LIVE_MARGIN_STRIKES * step
          centre = (visibleRange.lo + visibleRange.hi) / 2
        } else {
          centre = state.atmStrike ?? strikes[Math.floor(strikes.length / 2)]
        }
        const near = rows
          .filter((r) => Number(r.strike) >= lo && Number(r.strike) <= hi)
          .sort((a, b) => Math.abs(Number(a.strike) - centre) - Math.abs(Number(b.strike) - centre))
        const wanted = new Set()
        const legsOf = (row) => [...(row.ce_legs ?? []), ...(row.pe_legs ?? [])].filter((leg) => leg?.symbol)
        const all = rows.flatMap(legsOf)
        if (all.length <= MAX_LIVE_LEGS) return new Set(all.map((leg) => leg.symbol))
        const money = strikesNearMoney(rows, state.atmStrike)
        for (const row of [...rows.filter((r) => money.has(Number(r.strike))), ...near]) {
          for (const leg of legsOf(row)) {
            if (wanted.size >= MAX_LIVE_LEGS) return wanted
            wanted.add(leg.symbol)
          }
        }
        return wanted
      }

      // Bring the streamed legs in line with wantedLegs(). Only the difference
      // is subscribed or dropped: a recentred chain or a pan keeps every leg
      // still in view streaming, with its last tick. Replacing the whole set
      // dropped every live number whenever ATM moved one strike.
      const syncLive = () => {
        const exchange = state.optionsExchange
        if (typeof subscribeQuotes !== 'function' || !exchange || !state.marketOpen || !polledChain) {
          stopLive()
          return
        }
        if (liveExchange && liveExchange !== exchange) stopLive()
        liveExchange = exchange
        const wanted = wantedLegs(polledChain)
        for (const [symbol, unsubscribe] of liveSubs) {
          if (wanted.has(symbol)) continue
          unsubscribe()
          liveSubs.delete(symbol)
          dropLive(symbol)
        }
        for (const symbol of wanted) {
          if (liveSubs.has(symbol)) continue
          holdLive(symbol)
          // A function of its own: a feed that keeps its listeners in a Set would
          // take two charts passing the same one for a single listener.
          liveSubs.set(symbol, subscribeQuotes([{ symbol, exchange }], (tick) => onLiveTick(tick)))
        }
      }

      // Ticks arrive far faster than bars need repainting; fold them in on a
      // slow beat instead of recomputing on every one. The same beat follows
      // the visible strikes, so a pan or zoom streams what is now on screen.
      const stopBeat = onLiveBeat((now) => {
        if (cancelled) return
        adoptNewerAnswer()
        if (liveSubs.size || polledChain) syncLive()
        if (!liveDirty) return
        liveDirty = false
        redraw(false, now)
      })

      // Another chart has asked the server the same question since this one did
      // (its settings may differ: an expired pick falls back to the nearest
      // expiry). Take its answer, and wait a full beat from there: two charts
      // then stand on one set of numbers, for half the requests.
      let shownAnswer = null
      const adoptNewerAnswer = () => {
        const newest = shownAnswer && lastAnswers.get(shownAnswer.asked)
        if (!newest || newest === shownAnswer || newest.at <= shownAnswer.at || inFlight) return
        const settings = ctx.settings()
        if (dataKey(settings, ctx.symbol?.()) !== watchedKey) return
        const wantsChange = modeOf(settings) !== 'oi' || settings.outline !== false
        if (wantsChange && !newest.hasChange) return
        state.mode = modeOf(settings)
        showAnswer(newest)
        scheduleNext()
      }
      const showAnswer = (answer) => {
        applyChain(answer.body, answer.hasChange ? state.mode : 'oi', answer.hasChange, answer.meta, answer.at)
        state.changePending = answer.changePending
        lastFetchAt = answer.at
        shownAnswer = answer
      }

      // `force` is for a settings change: the run already in flight is for
      // settings nobody is looking at any more, so it is abandoned rather than
      // waited for. Bumping the generation is what abandons it - its own
      // `stale()` checks then stop it applying anything.
      const fetchChain = async (force) => {
        if (inFlight && !force) return
        inFlight = true
        const mine = ++generation
        lastFetchAt = Date.now()
        try {
          await runFetch(mine)
        } finally {
          if (mine === generation) inFlight = false
        }
      }

      const runFetch = async (mine) => {
        const stale = () => cancelled || mine !== generation
        const settings = ctx.settings()
        const underlying = resolveUnderlying(settings, ctx.symbol?.())
        state.mode = modeOf(settings)
        const requestKey = dataKey(settings, ctx.symbol?.())
        watchedKey = requestKey
        if (!underlying) {
          polledChain = null
          stopLive()
          state.chain = null
          state.hasChange = false
          state.problem = null
          state.loadingFor = ''
          return
        }
        state.loadingFor = underlying
        if (!state.chain) ctx.requestRecompute()

        try {
          const { exchange, expiries, dropped = [] } = await resolveExpiries(settings, underlying)
          if (stale()) return
          state.droppedPicks = dropped.length > 0 ? { dropped, shown: expiries[0] } : null
          // Nothing to ask for. Leave the screen as it is: a changed
          // instrument was already cleared by the settings watcher, and an
          // unchanged one keeps its last good chain through a failed lookup.
          // Say so, though: a blank profile with no reason was the worst of it.
          if (expiries.length === 0) {
            state.problem = { kind: 'no-expiries', underlying }
            ctx.requestRecompute()
            return
          }

          // What is asked once the expiries are worked out, for the other charts.
          const asked = ['asked', underlying, exchange, expiries.join(','), settings.strikes ?? 25].join('|')
          const keep = (answer) => {
            shownAnswer = { ...answer, asked, meta: metaOf(answer.body), at: state.updatedAt }
            rememberAnswer(requestKey, shownAnswer)
            rememberAnswer(asked, shownAnswer)
          }

          const request = async (includeChange) => {
            const res = await postProfileData({
              underlying,
              exchange,
              expiry_date: expiries[0],
              expiry_dates: expiries,
              interval: '5m',
              days: 1,
              strike_count: Math.max(1, Math.floor(Number(settings.strikes) || 25)),
              include_change: includeChange,
              // The chart already has its bars; fetching futures candles here
              // costs a broker history call per refresh for nothing.
              include_candles: false,
            })
            if (stale()) return null
            if (!res.ok) throw new Error(`profile request answered ${res.status}`)
            const body = await res.json()
            if (stale()) return null
            if (body?.status !== 'success') throw new Error('profile request was refused')
            return body
          }

          // The change columns carry yesterday's open interest too, so the
          // outline needs them even when the bars themselves show OI.
          const wantsChange = state.mode !== 'oi' || settings.outline !== false

          // Several expiries combined: max pain is taken over the nearest one's
          // contracts alone, which share this symbol prefix (NIFTY22SEP26). The
          // answer names the expiries in it; one no longer listed is left out.
          const metaOf = (body) => {
            const shown = body.expiry_dates?.length ? body.expiry_dates : expiries
            return shown.length > 1 ? { prefix: `${underlying}${shown[0]}`, expiry: shown[0], count: shown.length } : {}
          }

          // Open interest comes back in well under a second. The change
          // columns need yesterday's close for every leg, which is one broker
          // history call each on the first request of the session - so on a
          // first load, draw the fast answer straight away and upgrade it when
          // the slow one lands, rather than showing an empty chart while it
          // runs.
          //
          // Only on a first load. Once change columns are on screen, a routine
          // refresh asks once: the change answer already carries the open
          // interest. Asking twice cost two option-chain quotes per beat (the
          // server caches the two shapes separately) and, in between, swapped
          // the change bars for totals and dropped the outline for as long as
          // the second request took - up to twenty seconds every refresh.
          if (!wantsChange || !state.hasChange) {
            const oiBody = await request(false)
            if (!oiBody) return
            applyChain(oiBody, 'oi', false, metaOf(oiBody))
            if (!wantsChange) {
              keep({ body: oiBody, hasChange: false, changePending: false })
              return
            }
          }

          const changeBody = await request(true)
          if (!changeBody) return
          applyChain(changeBody, state.mode, true, metaOf(changeBody))
          // An underlying nobody has looked at today has no previous-session
          // OI cached for its legs. The backend fetches those in the
          // background rather than holding the request, so the change columns
          // arrive over the next few beats instead of all at once.
          state.changePending = changeBody.oi_change_pending === true
          keep({ body: changeBody, hasChange: true, changePending: state.changePending })
        } catch {
          // A failed poll is not worth tearing the indicator down for, but it
          // is worth saying: the bars on screen (if any) are now older than
          // they look. The next beat retries on its own.
          if (stale()) return
          state.problem = { kind: 'failed', underlying }
          ctx.requestRecompute()
        }
      }

      // The refresh beat, rescheduled after each attempt rather than a fixed
      // interval: a slow response cannot stack requests on top of itself.
      const beatSeconds = () => Math.max(60, Number(ctx.settings().refreshSeconds) || 180)

      // While the backend is still filling in anchors, come back far sooner
      // than the normal beat - the columns are visibly incomplete until then.
      const PENDING_BEAT_SECONDS = 15

      // A load that failed is tried again well before the normal beat.
      const FAILED_BEAT_SECONDS = 30

      // A closed market cannot move, so the beat stretches rather than stops.
      // Stopping outright is a trap: `state.marketOpen` is only ever updated
      // by a fetch, so a chart left open overnight would never learn that the
      // next session had started.
      const CLOSED_BEAT_SECONDS = 15 * 60

      const nextSeconds = () => {
        // The answer names today's open while it is ahead: waiting out a full
        // stretch left yesterday's bars on screen for up to 15 minutes after it.
        const opensIn = state.opensAt ? (state.opensAt - Date.now()) / 1000 : Infinity
        const closedSeconds = Math.min(CLOSED_BEAT_SECONDS, Math.max(PENDING_BEAT_SECONDS, opensIn))
        if (state.problem?.kind === 'failed') {
          return Math.max(FAILED_BEAT_SECONDS, state.marketOpen ? 0 : closedSeconds)
        }
        if (state.changePending) return PENDING_BEAT_SECONDS
        return state.marketOpen ? beatSeconds() : closedSeconds
      }

      const scheduleNext = (seconds = nextSeconds()) => {
        if (cancelled) return
        if (timer) clearTimeout(timer)
        // Up to 10s of jitter, so every chart open on this underlying does not
        // ask at the same instant.
        timer = setTimeout(beat, seconds * 1000 + Math.random() * 10000)
      }

      const beat = async () => {
        // Nothing on screen to update: skip the fetch and come back later.
        if (!document.hidden) await fetchChain()
        scheduleNext()
      }

      // The settings dialog gives no change event, so the watcher polls the
      // one string that decides what gets requested. A second is far below
      // what a person notices, and comparing a joined string costs nothing.
      const SETTINGS_POLL_MS = 1000
      let watchedKey = dataKey(ctx.settings(), ctx.symbol?.())
      let watchedView = viewKey(ctx.settings())

      // Mode or outline changed: draw the other columns of what is already
      // held. Only when the change columns are missing does it fetch them, and
      // without clearing the bars on screen.
      const applyView = () => {
        const settings = ctx.settings()
        state.mode = modeOf(settings)
        const wantsChange = state.mode !== 'oi' || settings.outline !== false
        if (state.hasChange || !wantsChange) {
          state.valueMode = state.hasChange ? state.mode : 'oi'
          ctx.requestRecompute()
          return
        }
        ctx.requestRecompute()
        fetchChain(true).finally(() => scheduleNext())
      }

      const watcher = setInterval(() => {
        if (cancelled) return
        const settings = ctx.settings()
        const next = dataKey(settings, ctx.symbol?.())
        if (next === watchedKey) {
          const view = viewKey(settings)
          if (view !== watchedView) {
            watchedView = view
            applyView()
          }
          return
        }
        watchedKey = next
        watchedView = viewKey(settings)
        forgetChanges()
        // A changed instrument invalidates what is on screen; clear it rather
        // than leave the previous underlying's bars up while the new one loads.
        polledChain = null
        stopLive()
        state.chain = null
        state.maxPain = null
        state.changePending = false
        // The new selection has no change columns yet, so its first load takes
        // the fast open-interest pass again.
        state.hasChange = false
        state.problem = null
        shownAnswer = null
        state.updatedAt = 0
        ctx.requestRecompute()
        fetchChain(true).finally(() => scheduleNext())
      }, SETTINGS_POLL_MS)

      // A fresh instance of a selection answered moments ago (the settings
      // dialog's Ok makes one) paints that answer now and keeps the beat it
      // was on, instead of clearing the chart and asking again.
      const held = lastAnswers.get(watchedKey)
      const heldAge = held ? Date.now() - held.at : Infinity
      const startSettings = ctx.settings()
      const startWantsChange = modeOf(startSettings) !== 'oi' || startSettings.outline !== false
      if (held && heldAge < beatSeconds() * 1000) {
        state.mode = modeOf(startSettings)
        showAnswer(held)
      }
      if (held && heldAge < beatSeconds() * 1000 && (held.hasChange || !startWantsChange) && !held.changePending) {
        // Never past today's open, which can come before the rest of the beat.
        scheduleNext(Math.max(1, Math.min(nextSeconds(), beatSeconds() - heldAge / 1000)))
      } else {
        fetchChain().finally(() => scheduleNext())
      }

      // A tab brought back to the front should not wait out the rest of a beat
      // it slept through - but flicking between tabs must not turn into a
      // request each time either.
      const onVisible = () => {
        if (document.hidden) return
        // Changes that came in while the tab was hidden are shown now.
        liveDirty = true
        if (Date.now() - lastFetchAt < nextSeconds() * 1000) return
        fetchChain().finally(() => scheduleNext())
      }
      document.addEventListener('visibilitychange', onVisible)

      return () => {
        cancelled = true
        if (timer) clearTimeout(timer)
        if (highlightTimer) clearTimeout(highlightTimer)
        if (frame) cancelAnimationFrame(frame)
        clearInterval(watcher)
        stopBeat()
        liveListeners.delete(onLiveOi)
        stopLive()
        document.removeEventListener('visibilitychange', onVisible)
        if (edgeCanvas) releaseRightEdge(edgeCanvas, edgeOwner)
        ctx.removePrimitive(primitive)
      }
    },
  })
}
