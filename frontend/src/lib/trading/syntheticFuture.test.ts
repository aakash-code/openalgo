import type { Bar, DataFeed } from 'openalgo-charts'
import { describe, expect, it, vi } from 'vitest'
import { ExpressionFeed } from './expressionFeed'
import { isSyntheticFuture, syntheticFormula, syntheticRows } from './syntheticFuture'

const CE = 'NFO:NIFTY05JAN2926200CE'
const PE = 'NFO:NIFTY05JAN2926200PE'
const FORMULA = `${CE}-${PE}+26200`

function server(expiries: string[], chain: unknown[], strike = 26200) {
  return vi.fn(async (path: string) =>
    path === 'expiry' ? { data: expiries } : { chain, atm_strike: strike }
  ) as unknown as Parameters<typeof syntheticFormula>[1]
}
const row = (strike: number) => ({
  strike,
  ce: { symbol: `NIFTY05JAN29${strike}CE` },
  pe: { symbol: `NIFTY05JAN29${strike}PE` },
})

describe('syntheticFormula', () => {
  it('is call minus put plus strike at the money of the nearest expiry', async () => {
    const api = server(['05-JAN-29', '12-JAN-29'], [row(26150), row(26200), row(26250)])
    expect(await syntheticFormula('NIFTY', api)).toBe(FORMULA)
    expect(api).toHaveBeenLastCalledWith('optionchain', {
      underlying: 'NIFTY',
      exchange: 'NSE_INDEX',
      expiry_date: '05JAN29',
      strike_count: 1,
    })
  })
  it('passes over an expiry that is over', async () => {
    const api = server(['06-JAN-26', '05-JAN-29'], [row(26200)])
    expect(await syntheticFormula('NIFTY', api)).toBe(FORMULA)
  })
  it('refuses when no expiry is listed', async () => {
    await expect(syntheticFormula('NIFTY', server([], []))).rejects.toThrow('Log in to your broker')
  })
  it('refuses a strike with only one side rather than charting another strike', async () => {
    const api = server(['05-JAN-29'], [row(26150), { ...row(26200), pe: null }])
    await expect(syntheticFormula('NIFTY', api)).rejects.toThrow('no call and put')
  })
})

describe('syntheticRows', () => {
  const names = (q: string, ex = ['NFO', 'BFO']) => syntheticRows(q, ex).map((r) => r.symbol)
  it('offers the index that was named', () => {
    expect(names('nifty')).toEqual(['NIFTY SYNTHETIC'])
    expect(names('NIFTY syn')).toEqual(['NIFTY SYNTHETIC'])
    expect(names('SENSEX')).toEqual(['SENSEX SYNTHETIC'])
  })
  it('lists all of them for the word alone, where the broker trades the options', () => {
    expect(names('synth')).toHaveLength(6)
    expect(names('synth', ['BFO'])).toEqual(['SENSEX SYNTHETIC', 'BANKEX SYNTHETIC'])
  })
  it('offers nothing for other symbols', () => {
    expect(names('NIFTY05JAN')).toEqual([])
    expect(names('RELIANCE')).toEqual([])
    expect(names('')).toEqual([])
    expect(names('NIFTY', ['CRYPTO'])).toEqual([])
  })
})

describe('isSyntheticFuture', () => {
  it('needs one contract and its own strike', () => {
    expect(isSyntheticFuture(FORMULA)).toBe(true)
    expect(isSyntheticFuture(`${CE}-${PE}+26250`)).toBe(false)
    expect(isSyntheticFuture(`${CE}-NFO:NIFTY05JAN2926250PE+26200`)).toBe(false)
    expect(isSyntheticFuture(`${CE}-${PE}`)).toBe(false)
  })
})

describe('the candles of a synthetic future', () => {
  const bar = (time: number, open: number, high: number, low: number, close: number): Bar => ({
    time,
    open,
    high,
    low,
    close,
  })
  // 5 minutes: call 150 to 160, put 120 to 110. In the second minute the call
  // stood at 170 with the put at 105, and in the third 140 with 125.
  const bars: Record<string, Bar[]> = {
    '5m:CE': [bar(300, 150, 175, 135, 160)],
    '5m:PE': [bar(300, 120, 130, 100, 110)],
    '1m:CE': [
      bar(300, 150, 150, 150, 150),
      bar(360, 170, 170, 170, 170),
      bar(420, 140, 140, 140, 140),
    ],
    '1m:PE': [
      bar(300, 120, 120, 120, 120),
      bar(360, 105, 105, 105, 105),
      bar(420, 125, 125, 125, 125),
    ],
  }
  const feed: DataFeed = {
    getBars: async (req) => bars[`${req.interval}:${req.symbol.slice(-2)}`] ?? [],
  }
  const load = (f: DataFeed) =>
    new ExpressionFeed(f, () => 'NFO').getBars({
      symbol: FORMULA,
      exchange: '',
      interval: '5m',
      from: 0,
      to: 600,
    })

  it('open and close by the formula, with the high and low its minutes reached', async () => {
    const [candle] = await load(feed)
    expect(candle).toMatchObject({ open: 26230, close: 26250, high: 26265, low: 26215 })
  })
  it('leaves out a candle that only one of the options has', async () => {
    const oneSided: DataFeed = {
      getBars: async (req) => {
        const legs = await feed.getBars(req)
        return req.symbol.endsWith('CE') ? [...legs, bar(600, 1, 1, 1, 1)] : legs
      },
    }
    expect((await load(oneSided)).map((b) => b.time)).toEqual([300])
  })
})
