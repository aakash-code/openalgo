import { webClient } from './client'

export type StrikeMode = 'auto' | 'fixed'
export type PriceOn = 'spot' | 'future' | 'synthetic'
export type VegaMethod = 'impact' | 'stockmojo'

export interface VegaLeg {
  price: number
  iv: number
  vega: number
}

export interface VegaStrikeRow {
  strike: number
  ce: VegaLeg | null
  pe: VegaLeg | null
  ce_impact: number
  pe_impact: number
}

export interface VegaAnalysisData {
  underlying: string
  date: string
  expiry: string
  interval: string
  atm: number
  strike_mode: StrikeMode
  window: number
  strikes: number[]
  future_symbol: string | null
  priced_on: PriceOn
  rate: number
  time: number[]
  spot: (number | null)[]
  future: (number | null)[]
  synthetic_future: (number | null)[]
  ce_impact: (number | null)[]
  pe_impact: (number | null)[]
  ce_change?: (number | null)[] | null
  pe_change?: (number | null)[] | null
  method?: VegaMethod
  call_strikes?: number[]
  put_strikes?: number[]
  ce_level: (number | null)[]
  pe_level: (number | null)[]
  avg_ce_vega: number | null
  avg_pe_vega: number | null
  strike_table: VegaStrikeRow[]
  missing_legs: string[]
  /** Where the lines came from: StockMojo's own data, or OpenAlgo's calculation. */
  source?: 'stockmojo' | 'own'
  /** Why StockMojo's data was not used, when it was asked for and could not be. */
  source_note?: string
  /** StockMojo's last minute, "YYYY-MM-DD HH:MM:SS" IST. */
  data_time?: string | null
}

export interface VegaAnalysisResponse {
  status: 'success' | 'error'
  message?: string
  data?: VegaAnalysisData
}

export const vegaAnalysisApi = {
  getData: async (params: {
    underlying: string
    exchange: string
    expiry_date: string
    interval: string
    date?: string
    window: number
    strike_mode: StrikeMode
    price_on: PriceOn
    method?: VegaMethod
  }): Promise<VegaAnalysisResponse> => {
    const response = await webClient.post<VegaAnalysisResponse>('/vegaanalysis/api/data', params)
    return response.data
  },
}
