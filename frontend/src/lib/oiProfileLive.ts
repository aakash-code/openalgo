import type { OIProfileChainItem, OIProfileLeg } from '@/api/oi-profile'
import { istDay } from '@/lib/agent/timeStamps'

type Side = 'ce' | 'pe'

/** The latest open interest a feed tick carried for one contract, and when. */
export interface LiveOi {
  oi: number
  /** Epoch ms the tick arrived. */
  at: number
}

/**
 * Key a live-OI map by exchange and symbol, uppercased the way
 * MarketDataManager normalises both, so a lowercase symbol in a profile answer
 * still finds its ticks.
 */
export const liveOiKey = (exchange: string, symbol: string): string =>
  `${exchange}:${symbol}`.toUpperCase()

const DAY_MS = 86_400_000
const IST_OFFSET_MS = 19_800_000
/** The server gives one answer to everyone who asks within this long, so it can be this old. */
const ANSWER_SHARED_MS = 60_000

/**
 * Whether a contract's last trade (epoch ms) was before today, IST.
 *
 * Until a contract trades, the feed repeats the last open interest it carried, which can miss
 * the exchange's settled close: laid over the profile, it is a change nobody made. No time says
 * nothing, and neither does one over five years old, longer than any option is listed: that
 * clock is not known (some feeds count seconds from 1980, which reads as ten years ago).
 */
export function lastTradedBeforeToday(
  lastTrade: number | undefined,
  now: number = Date.now()
): boolean {
  if (lastTrade === undefined) return false
  const midnight = Math.floor((now + IST_OFFSET_MS) / DAY_MS) * DAY_MS - IST_OFFSET_MS
  return lastTrade < midnight && lastTrade > midnight - 5 * 366 * DAY_MS
}

const sessionFormat = new Intl.DateTimeFormat('en-GB', {
  timeZone: 'Asia/Kolkata',
  day: 'numeric',
  month: 'short',
})

/**
 * What to call the session a change belongs to: "Today", or its date ("31 Dec") before the
 * open, when the figures on screen are still the last session's.
 */
export function changeLabel(session: string | null | undefined, now: number = Date.now()): string {
  return !session || session === istDay(now) ? 'Today' : sessionFormat.format(new Date(session))
}

/**
 * Lay live open interest from the WebSocket feed over a polled OI Profile.
 *
 * The profile answer is cached on the server and refreshed on a slow beat, so
 * on its own it lags the exchange. A broker whose feed carries `oi` lets the
 * page do better for free: the ticks are already flowing, so nothing extra is
 * asked of the broker. A leg with no usable tick keeps its polled number, which
 * is what makes this safe on brokers whose feed never sends it.
 *
 * - A tick of 0 is treated as unknown: some adapters send 0 when the packet
 *   simply did not carry OI, so 0 cannot be told apart from "not sent".
 * - A tick from before the answer (`answeredAt`, epoch ms) gives way to it, and
 *   one from after it stands until the next answer, however quiet the contract
 *   then is: dropped for its age, the column went back to an older figure.
 * - The change is the sum over legs with a known anchor (`base`) of
 *   `oi - base`, which is exactly how the server builds it: a leg without a
 *   base contributes nothing there either, so it never freezes the rest. With
 *   no anchor at all (a selected window, which has ended) it stays as polled.
 */
export function applyLiveOi(
  chain: OIProfileChainItem[],
  live: Map<string, LiveOi>,
  exchange: string,
  answeredAt: number = 0
): { chain: OIProfileChainItem[]; liveLegs: number } {
  let liveLegs = 0

  const liveOi = (leg: OIProfileLeg): number | null => {
    const tick = live.get(liveOiKey(exchange, leg.symbol))
    if (!tick || !(tick.oi > 0) || tick.at < answeredAt - ANSWER_SHARED_MS) return null
    return tick.oi
  }

  const next = chain.map((row) => {
    const out = { ...row }
    for (const side of ['ce', 'pe'] as Side[]) {
      const legs = row[`${side}_legs`]
      if (!legs?.length) continue

      let total = 0
      let change = 0
      let sawLive = false
      for (const leg of legs) {
        const tick = liveOi(leg)
        const oi = tick ?? leg.oi
        total += oi
        if (tick !== null) {
          sawLive = true
          liveLegs += 1
        }
        if (leg.base !== null) change += oi - leg.base
      }
      if (!sawLive) continue
      out[`${side}_oi`] = total
      if (legs.some((leg) => leg.base !== null)) out[`${side}_oi_change`] = change
    }
    return out
  })

  return { chain: next, liveLegs }
}
