import { apiClient } from './client'

export interface DeltaLeg {
  strike: number
  symbol: string
  delta: number
  ltp: number
  bid: number
  ask: number
  iv: number | null
  lotsize: number
  in_band: boolean
}

export interface DeltaPair {
  side: 'CE' | 'PE'
  name: string
  status: 'ready' | 'waiting'
  message?: string
  short?: DeltaLeg
  hedge?: DeltaLeg
  credit?: number
  width?: number
  lotsize?: number
  max_profit?: number
  max_loss?: number
  breakeven?: number
}

export interface DeltaSpreadsResponse {
  status: 'success' | 'error'
  message?: string
  underlying: string
  exchange: string
  expiry: string
  spot: number
  atm: number
  picked_at: string
  reason: string
  pairs: DeltaPair[]
  repick_at_920: boolean
}

export interface PlaceResponse {
  status: 'success' | 'error'
  message?: string
  quantity?: number
}

export interface OpenSpread {
  side: 'CE' | 'PE'
  name: string
  expiry: string
  short: { symbol: string; strike: number }
  hedge: { symbol: string; strike: number }
  qty: number
  entry_credit: number
  now: number
  pnl: number
}

export interface ActionResponse {
  status: 'success' | 'error'
  message?: string
  closed_qty?: number
  opened_qty?: number
  opened_side?: 'CE' | 'PE'
}

export const deltaSpreadsApi = {
  positions: async (apiKey: string, underlying: string) =>
    (
      await apiClient.post<{ status: string; spreads: OpenSpread[] }>('/deltaspreads', {
        apikey: apiKey,
        underlying,
        action: 'positions',
      })
    ).data,
  exit: async (apiKey: string, underlying: string, side: 'CE' | 'PE') =>
    (
      await apiClient.post<ActionResponse>('/deltaspreads', {
        apikey: apiKey,
        underlying,
        action: 'exit',
        side,
      })
    ).data,
  flip: async (apiKey: string, underlying: string, side: 'CE' | 'PE') =>
    (
      await apiClient.post<ActionResponse>('/deltaspreads', {
        apikey: apiKey,
        underlying,
        action: 'flip',
        side,
      })
    ).data,
  get: async (apiKey: string, underlying: string, action: 'get' | 'repick' = 'get') =>
    (
      await apiClient.post<DeltaSpreadsResponse>('/deltaspreads', {
        apikey: apiKey,
        underlying,
        action,
      })
    ).data,
  place: async (apiKey: string, underlying: string, side: 'CE' | 'PE', lots: number) =>
    (
      await apiClient.post<PlaceResponse>('/deltaspreads', {
        apikey: apiKey,
        underlying,
        action: 'place',
        side,
        lots,
      })
    ).data,
  setRepick: async (apiKey: string, on: boolean) =>
    (
      await apiClient.post('/deltaspreads', {
        apikey: apiKey,
        action: 'settings',
        repick_at_920: on,
      })
    ).data,
}
