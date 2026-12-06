import { render } from '@testing-library/react'
import { describe, expect, it, vi } from 'vitest'
import { PnlLine, sessionWindow } from './DeltaSpreadsPast'

describe('PnlLine', () => {
  it('gives each chart its own clip paths, so a second card shades against its own zero', () => {
    const pts = [
      { t: 1764131400, pnl: -100 },
      { t: 1764131460, pnl: 200 },
    ]
    const { container } = render(
      <>
        <PnlLine points={pts} />
        <PnlLine points={pts} />
      </>
    )
    const ids = [...container.querySelectorAll('clipPath')].map((c) => c.id)
    expect(ids).toHaveLength(4)
    expect(new Set(ids).size).toBe(4)
    for (const path of container.querySelectorAll('path[clip-path]')) {
      const ref = path.getAttribute('clip-path') ?? ''
      expect(ids.some((id) => ref === `url(#${CSS.escape(id)})`)).toBe(true)
    }
  })
})

describe('sessionWindow', () => {
  it('spans the IST session of the day, so a past spread opens on that day', () => {
    const w = sessionWindow('2026-11-26')
    expect(new Date(w.from * 1000).toISOString()).toBe('2026-11-26T03:45:00.000Z')
    expect(new Date(w.to * 1000).toISOString()).toBe('2026-11-26T10:00:00.000Z')
  })
})

describe('charting a past spread', () => {
  it('downloads a leg with no stored bars before opening the chart', async () => {
    const { deltaSpreadsApi } = await import('@/api/delta-spreads')
    const { DeltaSpreadsPast } = await import('./DeltaSpreadsPast')
    const { fireEvent, screen, waitFor } = await import('@testing-library/react')
    const leg = (strike: number, symbol: string) => ({
      strike,
      symbol,
      delta: 0.5,
      ltp: 100,
      bid: 0,
      ask: 0,
      iv: null,
      lotsize: 65,
      in_band: true,
    })
    const order: string[] = []
    vi.spyOn(deltaSpreadsApi, 'historyDays').mockResolvedValue({
      status: 'success',
      days: ['2026-11-26'],
    })
    vi.spyOn(deltaSpreadsApi, 'history').mockResolvedValue({
      status: 'success',
      underlying: 'NIFTY',
      exchange: 'NFO',
      day: '2026-11-26',
      picked_at: '10:00',
      expiry: '01DEC26',
      forward: 25800,
      source: 'bars',
      lotsize: 65,
      pairs: [
        {
          side: 'PE',
          name: 'Bull put',
          status: 'ready',
          short: leg(25900, 'NIFTY01DEC2625900PE'),
          hedge: leg(25400, 'NIFTY01DEC2625400PE'),
          credit: 181,
          max_profit: 1,
          max_loss: 1,
          breakeven: 1,
          replay: null,
        },
      ],
    } as never)
    vi.spyOn(deltaSpreadsApi, 'barsOn').mockImplementation(async (_k, sym) => {
      order.push(`check ${sym}`)
      return sym.endsWith('25400PE') ? 0 : 375
    })
    vi.spyOn(deltaSpreadsApi, 'historyDownload').mockImplementation(async () => {
      order.push('download')
      return { status: 'success', job_id: 'j', expiry: '01DEC26' }
    })
    vi.spyOn(deltaSpreadsApi, 'historyDownloadStatus').mockResolvedValue({
      state: 'completed',
      done: 2,
      total: 2,
    } as never)
    const onChart = vi.fn(() => order.push('chart'))
    vi.useFakeTimers({ shouldAdvanceTime: true })
    render(
      <DeltaSpreadsPast apiKey="k" underlying="NIFTY" onChart={onChart} onChartBoth={vi.fn()} />
    )
    fireEvent.change(await screen.findByLabelText('Past day'), { target: { value: '2026-11-26' } })
    fireEvent.click(screen.getByRole('button', { name: 'Show' }))
    fireEvent.click(await screen.findByRole('button', { name: 'Chart' }))
    await waitFor(() => expect(onChart).toHaveBeenCalled(), { timeout: 5000 })
    vi.useRealTimers()
    expect(order.slice(-2)).toEqual(['download', 'chart'])
    expect(onChart.mock.calls[0][1]).toEqual(sessionWindow('2026-11-26'))
  })
  it('offers every past day, not only the stored ones', async () => {
    const { deltaSpreadsApi } = await import('@/api/delta-spreads')
    const { DeltaSpreadsPast } = await import('./DeltaSpreadsPast')
    const { fireEvent, screen, waitFor } = await import('@testing-library/react')
    vi.spyOn(deltaSpreadsApi, 'historyDays').mockResolvedValue({
      status: 'success',
      days: ['2026-11-26'],
    })
    const history = vi.spyOn(deltaSpreadsApi, 'history').mockRejectedValue(new Error('x'))
    render(
      <DeltaSpreadsPast apiKey="k" underlying="NIFTY" onChart={vi.fn()} onChartBoth={vi.fn()} />
    )
    const box = await screen.findByLabelText('Past day')
    expect(box.getAttribute('list')).toBeNull()
    expect(document.querySelector('datalist')).toBeNull()
    await waitFor(() => expect((box as HTMLInputElement).value).toBe('2026-11-26'))
    fireEvent.change(box, { target: { value: '2026-11-18' } })
    fireEvent.click(screen.getByRole('button', { name: 'Show' }))
    await waitFor(() => expect(history).toHaveBeenCalled())
    expect(history.mock.lastCall?.[2]).toBe('2026-11-18')
  })
})
