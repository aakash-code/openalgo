import { afterEach, expect, it, vi } from 'vitest'
import { TradingTerminal } from './terminal'

type Loader = {
  loadTicket: number
  interval: string
  loadOutcome: { title?: string; detail?: string } | null
  loadExpression: (source: string, ticket: number, opts: object) => Promise<boolean>
  loadSyntheticFuture: (of: string, title: string, ticket: number, opts: object) => Promise<boolean>
}

afterEach(() => vi.restoreAllMocks())

function loader(api: (path: string) => Promise<unknown>) {
  const terminal = Object.create(TradingTerminal.prototype) as TradingTerminal
  vi.spyOn(terminal, 'api').mockImplementation(api as never)
  const inner = terminal as unknown as Loader
  Object.assign(inner, { loadTicket: 1, interval: '5m', loadOutcome: null })
  const charted = vi.spyOn(inner, 'loadExpression').mockResolvedValue(true)
  return { inner, charted }
}

const answers = async (path: string) =>
  path === 'expiry'
    ? { data: ['05-JAN-29'] }
    : {
        atm_strike: 26200,
        chain: [
          {
            strike: 26200,
            ce: { symbol: 'NIFTY05JAN2926200CE' },
            pe: { symbol: 'NIFTY05JAN2926200PE' },
          },
        ],
      }

it('charts the formula of the contracts it chose', async () => {
  const { inner, charted } = loader(answers)
  expect(await inner.loadSyntheticFuture('NIFTY', 'NIFTY SYNTHETIC', 1, {})).toBe(true)
  expect(charted).toHaveBeenCalledWith(
    'NFO:NIFTY05JAN2926200CE-NFO:NIFTY05JAN2926200PE+26200',
    1,
    {}
  )
})

it('does not chart over a symbol chosen while it was looking up the contracts', async () => {
  const { inner, charted } = loader(async (path) => {
    if (path === 'optionchain') inner.loadTicket = 2
    return answers(path)
  })
  expect(await inner.loadSyntheticFuture('NIFTY', 'NIFTY SYNTHETIC', 1, {})).toBe(false)
  expect(charted).not.toHaveBeenCalled()
})

it('says why when the contracts could not be read', async () => {
  vi.spyOn(console, 'error').mockImplementation(() => {})
  const { inner, charted } = loader(async () => {
    throw new Error('Your broker did not answer.')
  })
  expect(await inner.loadSyntheticFuture('NIFTY', 'NIFTY SYNTHETIC', 1, {})).toBe(false)
  expect(charted).not.toHaveBeenCalled()
  expect(JSON.stringify(inner.loadOutcome)).toContain('Your broker did not answer')
})
