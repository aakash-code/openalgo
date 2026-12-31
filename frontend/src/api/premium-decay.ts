import { webClient } from './client'
import type { StockMojoCalendar } from './vega-analysis'

/** One session of StockMojo's call and put premium totals, with the strikes behind them. */
export interface PremiumDecayData {
  underlying: string
  live: boolean
  /** "YYYY-MM-DD", the session shown. */
  date: string
  /** "YYYY-MM-DD". */
  expiry: string
  /** Minutes per candle: 1, 5, 15 or 60. */
  timeframe: number
  /** "YYYY-MM-DD HH:MM:SS" IST; past 1m, a few days. */
  time: string[]
  call: (number | null)[]
  put: (number | null)[]
  future: (number | null)[]
  /** Each day's call and put totals at the open, and at the first minute's close. */
  day_open: Record<string, (number | null)[]>
  first_close: Record<string, (number | null)[]>
  /** StockMojo's latest minute, live only. */
  data_time: string | null
  atm: number | null
  range: [number | null, number | null]
  strike_list: number[]
  /** What was asked for: option ids live, strike prices past; empty for All. */
  strikes: number[]
  instruments: number[]
  spot: number | null
  /** OpenAlgo's own data: contracts with no price at the open, left out until they trade. */
  unpriced?: string[]
  /** Live, when the last session has no prices yet: that day. `date` is the older one shown. */
  missing_day?: string
}

export interface PremiumDecayRequest {
  underlying: string
  date?: string
  expiry?: string
  timeframe: number
  range: number
  centre_strike?: number
  keep?: { strikes: number[]; instruments: number[] }
}

type Reply<T> = { status: 'success' | 'error'; message?: string; data?: T }

export const premiumDecayApi = {
  getData: async (body: PremiumDecayRequest): Promise<Reply<PremiumDecayData>> => {
    const response = await webClient.post<Reply<PremiumDecayData>>('/premiumdecay/api/data', body)
    return response.data
  },

  getSymbols: async (): Promise<Reply<string[]>> => {
    const response = await webClient.get<Reply<string[]>>('/premiumdecay/api/symbols')
    return response.data
  },

  getCalendar: async (params: {
    underlying: string
    date?: string
  }): Promise<Reply<StockMojoCalendar>> => {
    const response = await webClient.get<Reply<StockMojoCalendar>>('/premiumdecay/api/calendar', {
      params,
    })
    return response.data
  },
}
