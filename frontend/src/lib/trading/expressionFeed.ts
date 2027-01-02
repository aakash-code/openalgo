import type { Bar, BarsRequest, DataFeed } from 'openalgo-charts'
import {
  evaluateExpression,
  isPlainSymbol,
  parseExpression,
  type SymbolExpression,
} from 'openalgo-charts/transform'
import { addMinuteWicks, isOptionSpread } from './deltaSpread'
import { intervalSeconds, lookbackDays } from './intervals'
import { isSyntheticFormula } from './syntheticFuture'

/**
 * Is this search text arithmetic rather than one instrument?
 *
 * A parse failure answers no: a half-typed `NIFTY/` arrives on every
 * keystroke, and the ordinary symbol path already knows how to say that a
 * symbol is unknown.
 */
export function isChartExpression(text: string): boolean {
  const s = (text || '').trim()
  if (s === '' || isPlainSymbol(s)) return false
  try {
    parseExpression(s)
    return true
  } catch {
    return false
  }
}

/**
 * `NSE:RELIANCE` names its exchange; a bare leg inherits the pane's, which is
 * what a trader typing `NIFTY/RELIANCE` means.
 */
export function resolveLeg(
  leg: string,
  defaultExchange: string
): { symbol: string; exchange: string } {
  const cut = leg.indexOf(':')
  return cut > 0
    ? { exchange: leg.slice(0, cut), symbol: leg.slice(cut + 1) }
    : { exchange: defaultExchange, symbol: leg }
}

/**
 * Is this request for a computed chart, rather than for one instrument?
 *
 * **An exchange is what settles it, not the name.** Reading the symbol alone
 * cannot tell `BAJAJ-AUTO` from a subtraction, because to the grammar that is
 * exactly what it is: `isPlainSymbol` says no and `parseExpression` succeeds.
 * Every load goes through this feed, so a name with a hyphen in it was folded
 * as `BAJAJ` minus `AUTO` and fetched as two instruments that do not exist.
 * The symbol search resolved the instrument correctly, the terminal passed it
 * down correctly, and it was taken apart here, one layer below both.
 *
 * A computed chart carries no exchange and never can: it is several
 * instruments, possibly on different venues, which is why its legs resolve
 * against a default. One instrument always carries its own. So the request
 * already knows the answer, and nothing has to guess at the name.
 */
function isComputed(req: BarsRequest): boolean {
  if (req.exchange) return false
  return isChartExpression(req.symbol)
}

/**
 * Older pages in a row with no shared candle before a combination is taken to
 * have no more history: the number the loading controller tries per scroll.
 */
const MAX_EMPTY_PAGES = 4

/**
 * Whether this request pages back from the oldest bar loaded. The loading
 * controller sends `before` on those requests alone, though `getBars` does not
 * declare it.
 */
function isOlderPage(req: BarsRequest): boolean {
  return 'before' in req
}

/**
 * A history feed that also answers for an expression symbol.
 *
 * `NIFTY22SEP2623200CE+NIFTY22SEP2623200PE` is not an instrument the history
 * API knows, so a request for it fetches every leg through the inner feed (the
 * warm cache in front of REST) and folds them with `evaluateExpression`. The
 * loading controller only ever sees a DataFeed, so everything it does for a
 * plain symbol, the warm load, the repair after each bar closes, the gap
 * repair and paging, works for a combination unchanged. The legs of the most
 * recent fold are kept so the live path can start with one price per leg.
 */
export class ExpressionFeed implements DataFeed {
  /** Bars per leg from the most recent fold, keyed as the expression names them. */
  legBars: Record<string, readonly Bar[]> = {}
  private readonly inner: DataFeed
  private readonly defaultExchange: () => string
  /** Empty older pages in a row per chart, and where the last one ended, so a scroll past the first candle stops asking. */
  private readonly emptyPages = new Map<string, { count: number; to: number }>()

  constructor(inner: DataFeed, defaultExchange: () => string) {
    this.inner = inner
    this.defaultExchange = defaultExchange
  }

  async getBars(req: BarsRequest): Promise<Bar[]> {
    if (!isComputed(req)) return this.inner.getBars(req)
    const expr = parseExpression(req.symbol)
    // The pane's exchange. A folded request carries none of its own, by the
    // rule above, so this is the only source for a leg written without one.
    const fallback = this.defaultExchange()
    const older = isOlderPage(req)
    const chart = `${req.symbol}|${req.interval}`
    const to = req.to ?? 0
    const last = this.emptyPages.get(chart)
    // Paging only ever steps back, so a later window is a chart loaded again.
    const emptied = last && to < last.to ? last.count : 0
    if (older && emptied >= MAX_EMPTY_PAGES) return []
    // The first failure wins: a combination missing a leg is not a chart with
    // a gap, it is no chart at all.
    const loaded = await Promise.all(
      expr.symbols.map(async (leg) => {
        const bars = await this.inner.getBars({ ...req, ...resolveLeg(leg, fallback) })
        // On an older page a leg can simply not have traded, or not been listed.
        // An error there keeps the controller asking for that same window, and
        // the chart never moves past it; an empty page lets it step further back.
        if (!bars.length && !older) throw new Error(`no bars for ${leg}`)
        return [leg, bars] as const
      })
    )
    const legs: Record<string, readonly Bar[]> = Object.fromEntries(loaded)
    if (!older) this.legBars = legs
    // Combined leg activity uses each distinct leg once, independent of price
    // signs and coefficients. Price-only live quotes add no invented quantity.
    const bars = evaluateExpression(expr, legs, { volume: 'sum' })
    if (older) {
      this.emptyPages.set(chart, { count: bars.length ? 0 : emptied + 1, to })
      return bars
    }
    const minuteWicks = isOptionSpread(req.symbol) || isSyntheticFormula(req.symbol)
    return minuteWicks ? this.withMinuteWicks(expr, req, bars, fallback) : bars
  }

  /**
   * A Delta Spreads or call-minus-put-plus-strike formula above one minute takes its wicks from
   * the legs' minutes (see `addMinuteWicks`). Only the last week, as much as a one-minute
   * chart loads, so the extra fetch is bounded; older pages keep their bodies.
   */
  private async withMinuteWicks(
    expr: SymbolExpression,
    req: BarsRequest,
    bars: Bar[],
    fallback: string
  ): Promise<Bar[]> {
    const sec = intervalSeconds(req.interval)
    if (!sec || sec <= 60 || !bars.length) return bars
    const to = req.to ?? bars[bars.length - 1].time + sec
    const from = Math.max(req.from ?? bars[0].time, to - lookbackDays('1m') * 86400)
    try {
      const loaded = await Promise.all(
        expr.symbols.map(
          async (leg) =>
            [
              leg,
              await this.inner.getBars({
                ...req,
                ...resolveLeg(leg, fallback),
                interval: '1m',
                from,
                to,
              }),
            ] as const
        )
      )
      return addMinuteWicks(bars, evaluateExpression(expr, Object.fromEntries(loaded)), sec)
    } catch {
      // The wicks are extra detail: without the minutes the candles keep their
      // exact open and close, which is what this chart drew before.
      return bars
    }
  }

  /** A warm snapshot exists only for instruments; a combination is always folded fresh. */
  getCachedBars(req: BarsRequest): Promise<Bar[] | undefined> {
    if (isComputed(req) || !this.inner.getCachedBars) return Promise.resolve(undefined)
    return this.inner.getCachedBars(req)
  }
}
