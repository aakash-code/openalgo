import { webClient } from './client'

/** The underlying's one-minute candles; "YYYY-MM-DD HH:MM:SS" IST times. */
export interface SmartOiSpot {
  time: string[]
  open: number[]
  high: number[]
  low: number[]
  close: number[]
}

/**
 * One session of call and put open interest totals, minute by minute. Live,
 * the first point is the session before's close, which every change is
 * measured from; a past day starts at the open.
 */
export interface SmartOiData {
  /** "openalgo": OpenAlgo's own record; "stockmojo" with VEGA_SOURCE=stockmojo_first. */
  source: 'stockmojo' | 'openalgo'
  /** Why StockMojo could not answer, when the record answered instead. */
  fallback_reason?: string
  /** The record's: "official close", "last reading" or "open", what its changes are measured from. */
  anchor?: string | null
  /** The record's: some minutes were not read and carry the reading before them. */
  sparse?: boolean
  /** The record's: readings due at a candle's close that failed. */
  missed?: number
  underlying: string
  live: boolean
  /** "YYYY-MM-DD", the session shown. */
  date: string
  /** "YYYY-MM-DD". */
  expiry: string | null
  time: string[]
  co: number[]
  po: number[]
  cv: number[]
  pv: number[]
  atm: number | null
  /** The lowest and highest strike counted. */
  range: [number | null, number | null]
  strike_list: number[]
  /** StockMojo's latest minute, live only. */
  data_time: string | null
  /** The plan stopped the answer short of the session's latest minute. */
  limited: boolean
  spot: SmartOiSpot
}

export interface SmartOiRequest {
  underlying: string
  date?: string
  expiry?: string
  /** Strikes either side; 0 counts every strike. */
  range: number
  centre_strike?: number
}

type Reply<T> = { status: 'success' | 'error'; message?: string; data?: T }

export const smartOiApi = {
  getData: async (body: SmartOiRequest): Promise<Reply<SmartOiData>> => {
    const response = await webClient.post<Reply<SmartOiData>>('/smartoi/api/data', body)
    return response.data
  },
}
