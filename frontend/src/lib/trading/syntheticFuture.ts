import type { Bar, BarsRequest, DataFeed } from 'openalgo-charts'
import { utcSecondsToIstDateString } from 'openalgo-charts'
import { readJsonReply } from '@/lib/jsonReply'
import type { SearchRow } from './terminal'

/** The indices a synthetic future is offered for, and where their options trade. */
const OPTIONS: Readonly<Record<string, string>> = {
  NIFTY: 'NFO',
  BANKNIFTY: 'NFO',
  MIDCPNIFTY: 'NFO',
  SENSEX: 'BFO',
}

const SUFFIX = ' SYNTHETIC'
const LABEL = 'SYNTHETIC FUTURE'

/** What the server draws by itself; every longer timeframe is built from these. */
export const SYNTHETIC_INTERVALS: readonly string[] = [
  '1m',
  '3m',
  '5m',
  '10m',
  '15m',
  '30m',
  '1h',
  'D',
]

/** The index a symbol is the synthetic future of, or null for any other symbol. */
export function syntheticUnderlying(symbol: string): string | null {
  const name = symbol.endsWith(SUFFIX) ? symbol.slice(0, -SUFFIX.length) : ''
  return Object.hasOwn(OPTIONS, name) ? name : null
}

/**
 * The synthetic futures a search text asks for: `NIFTY` or `NIFTY SYN` names
 * one, and `SYN` alone lists them all. Only for options the broker trades.
 */
export function syntheticRows(query: string, exchanges: readonly string[]): SearchRow[] {
  const typed = query.trim().toUpperCase().replace(/\s+/g, ' ')
  const all = typed.length >= 3 && LABEL.startsWith(typed)
  return Object.entries(OPTIONS)
    .filter(
      ([name, options]) =>
        exchanges.includes(options) &&
        (all ||
          typed === name ||
          (typed.length > name.length && `${name} ${LABEL}`.startsWith(typed)))
    )
    .map(([name, options]) => ({
      symbol: `${name}${SUFFIX}`,
      exchange: options,
      name: 'Synthetic future',
      instrumenttype: 'SYN',
    }))
}

/** The call and put the live price is made of now. */
export interface SyntheticContracts {
  exchange: string
  expiry: string
  strike: number
  call: string
  put: string
}

interface Reply {
  status: string
  message?: string
  data?: (Omit<Bar, 'time'> & { timestamp: number })[]
  contracts?: SyntheticContracts | null
}

/**
 * A history feed that also answers for a synthetic future.
 *
 * The server draws each day from that day's own options, which a formula of
 * one contract cannot do: a week before its expiry that contract hardly
 * traded. Everything above this feed (the cache, the other timeframes, the
 * indicators) then treats it as one instrument.
 */
export class SyntheticFutureFeed implements DataFeed {
  private readonly inner: DataFeed
  private readonly current = new Map<string, SyntheticContracts>()

  constructor(inner: DataFeed) {
    this.inner = inner
  }

  /** What a synthetic future's live price is made of, once its candles were read. */
  contracts(symbol: string): SyntheticContracts | undefined {
    return this.current.get(symbol)
  }

  async getBars(req: BarsRequest): Promise<Bar[]> {
    const underlying = syntheticUnderlying(req.symbol)
    if (!underlying) return this.inner.getBars(req)
    if (req.from === undefined || req.to === undefined) {
      throw new Error('A synthetic future needs the days to draw.')
    }
    const query = new URLSearchParams({
      underlying,
      interval: req.interval,
      from: utcSecondsToIstDateString(req.from),
      to: utcSecondsToIstDateString(req.to),
    })
    const response = await fetch(`/charts/api/synthetic?${query}`, {
      headers: { Accept: 'application/json' },
      signal: req.signal,
    })
    const reply = await readJsonReply<Reply>(response)
    if (reply.status !== 'success' || !reply.data) {
      throw new Error(reply.message ?? 'The synthetic future could not be read. Try again.')
    }
    if (reply.contracts) this.current.set(req.symbol, reply.contracts)
    return reply.data.map(({ timestamp, ...prices }) => ({ time: timestamp, ...prices }))
  }
}

/** Whether a formula is the call minus the put plus the strike of one contract. */
export function isSyntheticFormula(symbol: string): boolean {
  const m = /^([A-Z]+:[A-Z0-9.]+)CE-([A-Z]+:[A-Z0-9.]+)PE\+([0-9.]+)$/.exec(symbol)
  return m !== null && m[1] === m[2] && m[1].endsWith(m[3])
}
