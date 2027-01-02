import type { ExpiryResponse } from '@/api/option-chain'
import type { OptionChainResponse } from '@/types/option-chain'
import { expired } from './deltaSpread'
import type { SearchRow } from './terminal'

/** The server call this needs, which a chart pane already has. */
type Api = <T>(path: string, body: Record<string, unknown>) => Promise<T>

/** The indices a synthetic future is offered for: where each is quoted, and where its options trade. */
const UNDERLYINGS: Readonly<Record<string, { exchange: string; options: string }>> = {
  NIFTY: { exchange: 'NSE_INDEX', options: 'NFO' },
  BANKNIFTY: { exchange: 'NSE_INDEX', options: 'NFO' },
  FINNIFTY: { exchange: 'NSE_INDEX', options: 'NFO' },
  MIDCPNIFTY: { exchange: 'NSE_INDEX', options: 'NFO' },
  SENSEX: { exchange: 'BSE_INDEX', options: 'BFO' },
  BANKEX: { exchange: 'BSE_INDEX', options: 'BFO' },
}

const LABEL = 'SYNTHETIC FUTURE'

/**
 * The synthetic futures a search text asks for: `NIFTY` or `NIFTY SYN` names
 * one, and `SYN` alone lists them all. Only for options the broker trades.
 */
export function syntheticRows(query: string, exchanges: readonly string[]): SearchRow[] {
  const typed = query.trim().toUpperCase().replace(/\s+/g, ' ')
  const all = typed.length >= 3 && LABEL.startsWith(typed)
  return Object.entries(UNDERLYINGS)
    .filter(([name, { options }]) => {
      if (!exchanges.includes(options)) return false
      return (
        all ||
        typed === name ||
        (typed.length > name.length && `${name} ${LABEL}`.startsWith(typed))
      )
    })
    .map(([name, { options }]) => ({
      symbol: `${name} SYNTHETIC`,
      exchange: options,
      name: 'Synthetic future, nearest expiry at the money',
      instrumenttype: 'SYN',
      syntheticOf: name,
    }))
}

/**
 * The chart formula of an index's synthetic future: call minus put plus strike,
 * at the strike nearest the index now and the nearest expiry.
 *
 * The strike stays the same for the whole chart. Changing it from candle to
 * candle would put a jump in the price that no contract ever made.
 */
export async function syntheticFormula(underlying: string, api: Api): Promise<string> {
  const market = UNDERLYINGS[underlying]
  if (!market) throw new Error(`${underlying} has no synthetic future chart.`)
  const listed = await api<ExpiryResponse>('expiry', {
    symbol: underlying,
    exchange: market.options,
    instrumenttype: 'options',
  })
  const expiry = (listed.data ?? []).map((d) => d.replace(/-/g, '')).find((d) => !expired(d))
  if (!expiry) {
    throw new Error(
      `No ${underlying} options are listed. Log in to your broker so today's contract list is downloaded.`
    )
  }
  const { chain, atm_strike: strike } = await api<OptionChainResponse>('optionchain', {
    underlying,
    exchange: market.exchange,
    expiry_date: expiry,
    strike_count: 1,
  })
  const row = chain?.find((r) => r.strike === strike)
  if (!row?.ce?.symbol || !row.pe?.symbol) {
    throw new Error(`${underlying} ${expiry} has no call and put at the strike nearest the index.`)
  }
  return `${market.options}:${row.ce.symbol}-${market.options}:${row.pe.symbol}+${strike}`
}

/** Whether a formula is the call minus the put plus the strike of one contract. */
export function isSyntheticFuture(symbol: string): boolean {
  const m = /^([A-Z]+:[A-Z0-9.]+)CE-([A-Z]+:[A-Z0-9.]+)PE\+([0-9.]+)$/.exec(symbol)
  return m !== null && m[1] === m[2] && m[1].endsWith(m[3])
}
