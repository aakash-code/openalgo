import { webClient } from './client'

export interface SideSeries {
  /** Per strike, per minute: the traded close, null where it did not trade. */
  close: (number | null)[][]
  iv: (number | null)[][]
  delta: (number | null)[][]
}

export interface DayExpiry {
  code: string
  date: string
  expiry_ts: number
  lot_size: number
  strikes: number[]
  forward: (number | null)[]
  ce: SideSeries
  pe: SideSeries
}

export interface DayBlock {
  underlying: string
  exchange: string
  date: string
  /** Epoch seconds of 09:15 IST; minute m is start + m * 60. */
  start: number
  step: number
  spot: number[]
  expiries: DayExpiry[]
  has_oi: boolean
}

export interface Calendar {
  underlying: string
  first: string
  last: string
  days: string[]
}

export interface SavedSessionRow {
  id: string
  name: string
  date: string
  saved_at: string
  pnl: number
  legs_count: number
}

export interface SavedSession<L = unknown> extends SavedSessionRow {
  clock: number
  settings: Record<string, unknown>
  legs: L[]
}

interface Reply<T> {
  status: 'success' | 'error'
  message?: string
  data?: T
}

async function call<T>(body: Record<string, unknown>): Promise<T> {
  const res = await webClient.post<Reply<T>>('/simulator/api', body)
  if (res.data.status !== 'success' || res.data.data === undefined) {
    throw new Error(res.data.message || 'The simulator could not answer.')
  }
  return res.data.data
}

export const simulatorApi = {
  calendar: () => call<Calendar>({ action: 'calendar' }),
  day: (date: string) => call<DayBlock>({ action: 'day', date }),
  charges: (fills: { action: 'BUY' | 'SELL'; price: number; quantity: number }[]) =>
    call<{ total: number; enabled: boolean }[]>({ action: 'charges', fills }),
  margin: (spot: number, legs: { action: 'BUY' | 'SELL'; quantity: number; price: number }[]) =>
    call<{ total: number }>({ action: 'margin', spot, legs }),
  sessions: () => call<SavedSessionRow[]>({ action: 'sessions' }),
  save: (body: Record<string, unknown>) =>
    call<{ id: string; name: string }>({ action: 'save', ...body }),
  load: <L>(id: string) => call<SavedSession<L>>({ action: 'load', id }),
  remove: async (id: string) => {
    const res = await webClient.post<Reply<unknown>>('/simulator/api', { action: 'delete', id })
    if (res.data.status !== 'success') throw new Error(res.data.message || 'Not deleted.')
  },
}
