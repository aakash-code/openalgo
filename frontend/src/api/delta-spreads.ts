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
  short_delta?: number
  hedge_delta?: number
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

export interface ReplayPoint {
  t: number
  value: number
  pnl: number
}

export interface Replay {
  points: ReplayPoint[]
  exit_time: number
  exit_value: number
  /** Profit or loss of one lot at the exit, before charges. */
  pnl: number
  best: { t: number; pnl: number }
  worst: { t: number; pnl: number }
  /** The longest stretch with no stored price, when over five minutes. */
  gap?: { from: number; to: number } | null
}

/** A past side is "missing" when it rests on strikes the store lacks. */
export type PastPair = Omit<DeltaPair, 'status'> & {
  status: DeltaPair['status'] | 'missing'
  replay?: Replay | null
}

export interface PastPickResponse {
  /** A side rests on strikes the store lacks; downloading the day fills them. */
  missing?: boolean
  status: 'success' | 'error'
  message?: string
  underlying: string
  exchange: string
  day: string
  picked_at: string
  expiry: string
  forward: number | null
  source: 'ticks' | 'bars'
  lotsize: number
  pairs: PastPair[]
}

export const deltaSpreadsApi = {
  historyDays: async (apiKey: string, underlying: string) =>
    (
      await apiClient.post<{ status: string; days: string[] }>('/deltaspreads', {
        apikey: apiKey,
        underlying,
        action: 'history_days',
      })
    ).data,
  history: async (apiKey: string, underlying: string, date: string, time: string) =>
    (
      await apiClient.post<PastPickResponse>('/deltaspreads', {
        apikey: apiKey,
        underlying,
        action: 'history',
        date,
        time,
      })
    ).data,
  /** How many 1-minute bars are stored for one contract on one day. */
  barsOn: async (apiKey: string, symbol: string, exchange: string, date: string) =>
    (
      (
        await apiClient.post<{ data?: unknown[] }>('/history', {
          apikey: apiKey,
          symbol,
          exchange,
          interval: '1m',
          start_date: date,
          end_date: date,
        })
      ).data.data ?? []
    ).length,
  historyDownload: async (apiKey: string, underlying: string, date: string) =>
    (
      await apiClient.post<{ status: string; job_id: string; expiry: string }>('/deltaspreads', {
        apikey: apiKey,
        underlying,
        action: 'history_download',
        date,
      })
    ).data,
  historyDownloadStatus: async (apiKey: string, jobId: string) =>
    (
      await apiClient.post<{
        status: string
        state: string
        total: number
        done: number
        failed: number
      }>('/deltaspreads', { apikey: apiKey, action: 'history_download_status', job_id: jobId })
    ).data,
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
  setDeltas: async (apiKey: string, shortDelta: number, hedgeDelta: number) =>
    (
      await apiClient.post('/deltaspreads', {
        apikey: apiKey,
        action: 'settings',
        short_delta: shortDelta,
        hedge_delta: hedgeDelta,
      })
    ).data as { short_delta: number; hedge_delta: number },
}
