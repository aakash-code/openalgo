// Owner passcode lock (fork feature). See utils/owner_lock.py.
import { webClient } from '@/api/client'

export interface OwnerLockStatus {
  enabled: boolean
  unlocked: boolean
  expires_in: number
  unlock_minutes: number
}

export const ownerLockApi = {
  status: async (): Promise<OwnerLockStatus> =>
    (await webClient.get<OwnerLockStatus>('/owner-lock/status')).data,
  unlock: async (passcode: string) =>
    (await webClient.post('/owner-lock/unlock', { passcode })).data,
  lock: async () => (await webClient.post('/owner-lock/lock')).data,
  setPasscode: async (body: {
    new_passcode?: string
    current_passcode?: string
    login_password?: string
    remove?: boolean
  }) => (await webClient.post('/owner-lock/passcode', body)).data,
}

/**
 * The server's own sentence for a refused request. It names how long passcode
 * entry is paused, which grows to hours, so it is never replaced by a fixed one.
 */
export function ownerLockError(err: unknown, fallback: string): string {
  const response = (err as { response?: { data?: { message?: unknown } } })?.response
  const message = response?.data?.message
  return typeof message === 'string' && message ? message : fallback
}
