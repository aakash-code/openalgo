import { OpenAlgoTradeFeed } from 'openalgo-charts'
import { readJsonReply } from '@/lib/jsonReply'
import type { Position } from '@/types/trading'

type TradeFeed = InstanceType<typeof OpenAlgoTradeFeed>

/** What a read returned. A book that could not be read is undefined, never empty. */
export interface Books {
  orders?: Awaited<ReturnType<TradeFeed['getOrders']>>
  positions?: Position[]
}

const REFRESH_MS = 8000

/**
 * The order book and position book, refreshed once for every chart pane on a page.
 *
 * Refreshed by each pane, a page with four charts asked for both 1,800 times an
 * hour, and in Sandbox mode a position book costs a quotes request at the broker.
 * The panes share the order feed too, because a pane can only change an order
 * that its own feed has read.
 */
export class PageBooks {
  readonly trade: TradeFeed
  private readonly apiKey: string
  private readonly panes = new Set<(books: Books) => void>()
  private timer: ReturnType<typeof setInterval> | null = null

  constructor(apiKey: string, strategy: string) {
    this.apiKey = apiKey
    this.trade = new OpenAlgoTradeFeed({ baseUrl: '', apiKey, strategy })
  }

  /** Both books as they are now, for a pane that has just sent or seen an order. */
  async read(): Promise<Books> {
    const [orders, positions] = await Promise.allSettled([
      this.trade.getOrders(),
      this.readPositions(),
    ])
    return {
      orders: orders.status === 'fulfilled' ? orders.value : undefined,
      positions: positions.status === 'fulfilled' ? positions.value : undefined,
    }
  }

  /** Hand `show` every scheduled refresh until the returned function is called. */
  watch(show: (books: Books) => void): () => void {
    this.panes.add(show)
    this.timer ??= setInterval(() => this.refresh(), REFRESH_MS)
    return () => {
      this.panes.delete(show)
      if (this.panes.size > 0 || !this.timer) return
      clearInterval(this.timer)
      this.timer = null
    }
  }

  private refresh() {
    if (document.hidden) return
    const read = this.read()
    for (const show of this.panes) void read.then(show)
  }

  /** Not through `tradingApi`, whose client sends the page to the login screen on a 401. */
  private async readPositions(): Promise<Position[]> {
    const res = await fetch('/api/v1/positionbook', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ apikey: this.apiKey }),
    })
    const reply = await readJsonReply<{ status?: string; data?: Position[] }>(res)
    if (reply.status === 'error') throw new Error('The position book could not be read')
    return reply.data ?? []
  }
}

let page: { apiKey: string; books: PageBooks } | null = null

/** The books every pane of this page shares. */
export function pageBooks(apiKey: string, strategy: string): PageBooks {
  if (page?.apiKey !== apiKey) page = { apiKey, books: new PageBooks(apiKey, strategy) }
  return page.books
}
