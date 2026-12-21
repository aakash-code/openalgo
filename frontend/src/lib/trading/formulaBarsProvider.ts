import type {
  Bar,
  DataFeed,
  IndicatorBarsProvider,
  IndicatorBarsProviderAccess,
  IndicatorBarsRequest,
  IndicatorSnapshotRequest,
  RequestedBarsSnapshot,
} from 'openalgo-charts'
import { intervalSeconds } from './intervals'

/** A trading session in seconds (09:15 to 15:30), for sizing a warmup window. */
const SESSION_SECONDS = 22_500

/**
 * Seconds of calendar time that hold `bars` bars of `sec`, with room for
 * nights, weekends and holidays.
 */
function warmupSpan(bars: number, sec: number | null): number {
  if (!sec) return bars * 86_400 * 1.6
  const days = Math.ceil((bars * sec) / SESSION_SECONDS)
  return (days * 1.6 + 4) * 86_400
}

/**
 * Let an indicator read a formula chart's history at another timeframe.
 *
 * The indicator history path is built on a feed that knows single instruments,
 * so a study set to 5m on a 1m `NFO:A-NFO:B` chart asked the server for an
 * instrument named after the whole formula and was refused. A formula request
 * goes through `formulaFeed` instead (the feed the chart itself draws a formula
 * from, which loads each leg and folds them); every other request is answered
 * by `provider` unchanged.
 *
 * `isChartFormula` says whether a symbol is the formula the chart is showing.
 * The name alone cannot say: `BAJAJ-AUTO` parses as a subtraction, so a study
 * comparing against that stock must still reach the ordinary path.
 */
export function withFormulaBars(
  provider: IndicatorBarsProvider | IndicatorBarsProviderAccess,
  formulaFeed: DataFeed,
  now: () => number,
  isChartFormula: (symbol: string) => boolean
): IndicatorBarsProviderAccess {
  const isFormula = (request: IndicatorBarsRequest): boolean =>
    !request.exchange && isChartFormula(request.symbol)
  const access: IndicatorBarsProviderAccess =
    typeof provider === 'function' ? { requestBars: provider } : provider

  const formulaBars = (request: IndicatorBarsRequest, from: number): Promise<Bar[]> =>
    formulaFeed.getBars({
      symbol: request.symbol,
      exchange: '',
      interval: request.interval,
      from,
      to: request.to,
      ...(request.signal ? { signal: request.signal } : {}),
    })

  const requestSnapshot = async (
    request: IndicatorSnapshotRequest
  ): Promise<RequestedBarsSnapshot> => {
    // A formula has no recorded history of when each value became known, so
    // a replay's "as known then" cannot be honoured: refuse rather than guess.
    if (request.asOf !== undefined) {
      throw new Error('A formula chart cannot replay its history as it was known then.')
    }
    const sec = intervalSeconds(request.interval)
    const from = request.from - warmupSpan(request.warmupBars ?? 0, sec)
    const bars = await formulaBars(request, from)
    const at = now()
    const availableAt = bars.map((b) => (sec ? b.time + sec : null))
    return {
      bars,
      availableAt,
      confirmed: availableAt.map((t) => t !== null && t <= at),
    }
  }

  // Fields copied by name, never spread: a provider built as a class keeps its
  // methods on the prototype, and a spread would drop them. Snapshots are
  // offered only when the provider offers them, so a chart without them keeps
  // the behaviour the library chose for it.
  const wrapped: IndicatorBarsProviderAccess = {
    requestBars: (request) =>
      isFormula(request) ? formulaBars(request, request.from) : access.requestBars(request),
  }
  if (access.supportsWarmup !== undefined) wrapped.supportsWarmup = access.supportsWarmup
  if (access.requestSnapshot) {
    wrapped.requestSnapshot = (request) =>
      isFormula(request) ? requestSnapshot(request) : access.requestSnapshot!(request)
  }
  return wrapped
}
