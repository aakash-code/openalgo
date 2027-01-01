import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { type Books, PageBooks, pageBooks } from './pageBooks'

const POSITION = { symbol: 'BHEL', exchange: 'NSE', product: 'MIS', quantity: 5, average_price: 1 }

let asked: string[]
let failing: Set<string>
let books: PageBooks
let hidden: boolean

beforeEach(() => {
  vi.useFakeTimers()
  asked = []
  failing = new Set()
  hidden = false
  vi.spyOn(document, 'hidden', 'get').mockImplementation(() => hidden)
  vi.stubGlobal(
    'fetch',
    vi.fn(async (url: string) => {
      const book = url.split('/').pop() as string
      asked.push(book)
      if (failing.has(book)) return Response.json({ status: 'error' }, { status: 503 })
      const data = book === 'positionbook' ? [POSITION] : { orders: [] }
      return Response.json({ status: 'success', data })
    })
  )
  books = new PageBooks('key', 'chart-trading')
})

afterEach(() => {
  vi.unstubAllGlobals()
  vi.restoreAllMocks()
  vi.useRealTimers()
})

/** Four chart panes on one page, and what each was handed. */
function fourPanes() {
  const shown: Books[][] = [[], [], [], []]
  const stops = shown.map((seen) => books.watch((read) => seen.push(read)))
  return { shown, stops }
}

describe('the books every chart pane shares', () => {
  it('reads each book once per refresh however many panes are open', async () => {
    const { shown } = fourPanes()
    await vi.advanceTimersByTimeAsync(8000)
    expect(asked.sort()).toEqual(['orderbook', 'positionbook'])
    for (const seen of shown) expect(seen).toEqual([{ orders: [], positions: [POSITION] }])

    await vi.advanceTimersByTimeAsync(8000)
    expect(asked).toHaveLength(4)
  })

  it('asks for nothing while the page is hidden, and goes on when it is back', async () => {
    const { shown } = fourPanes()
    hidden = true
    await vi.advanceTimersByTimeAsync(80_000)
    expect(asked).toEqual([])

    hidden = false
    await vi.advanceTimersByTimeAsync(8000)
    expect(shown[3]).toHaveLength(1)
  })

  it('stops with the last pane, not the first', async () => {
    const { shown, stops } = fourPanes()
    for (const stop of stops.slice(1)) stop()
    await vi.advanceTimersByTimeAsync(8000)
    expect(shown.map((seen) => seen.length)).toEqual([1, 0, 0, 0])

    stops[0]()
    expect(vi.getTimerCount()).toBe(0)
  })

  it('reads again for a pane that has just sent an order', async () => {
    fourPanes()
    await vi.advanceTimersByTimeAsync(8000)
    await books.read()
    expect(asked).toHaveLength(4)
  })

  it('leaves a book it could not read undefined, never empty', async () => {
    failing.add('positionbook')
    expect(await books.read()).toEqual({ orders: [], positions: undefined })
    failing = new Set(['orderbook'])
    expect(await books.read()).toEqual({ orders: undefined, positions: [POSITION] })
  })

  it('is one per page, and a new one when the API key is replaced', () => {
    const first = pageBooks('key-1', 'chart-trading')
    expect(pageBooks('key-1', 'chart-trading')).toBe(first)
    expect(pageBooks('key-2', 'chart-trading')).not.toBe(first)
  })
})
