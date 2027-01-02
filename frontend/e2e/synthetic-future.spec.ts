import { expect, type Page, test } from '@playwright/test'

/**
 * A synthetic future charted from the symbol search, on the real /charts page.
 *
 * Runs against the Vite dev server with no Flask backend: everything the page
 * asks for is answered here, and nothing is let through to a server.
 */

test.use({ viewport: { width: 1400, height: 800 } })
test.skip(({ browserName }) => browserName !== 'chromium', 'the formula is engine independent')

const STRIKE = 26200
const SECONDS: Record<string, number> = { '1m': 60, '3m': 180, '5m': 300, '15m': 900, D: 86400 }

const json = (body: unknown, status = 200) => ({
  status,
  contentType: 'application/json',
  body: JSON.stringify(body),
})

/** Candles of an option whose price swings, folded from its minutes. */
function candles(call: boolean, interval: string) {
  const step = SECONDS[interval] ?? 300
  const open = Math.floor(Date.parse('2029-01-02T09:15:00+05:30') / 1000)
  const price = (minute: number) =>
    call ? 150 + 40 * Math.sin(minute / 30) : 120 - 35 * Math.sin(minute / 30)
  const out = []
  for (let t = 0; t < 375 * 60; t += step) {
    const minutes = Array.from({ length: step / 60 + 1 }, (_, i) => price(t / 60 + i))
    out.push({
      timestamp: open + t,
      open: minutes[0],
      high: Math.max(...minutes),
      low: Math.min(...minutes),
      close: minutes.at(-1),
      volume: 100,
    })
  }
  return out
}

async function openCharts(page: Page, chainAnswers = true) {
  const asked: string[] = []
  await page.clock.install({ time: new Date('2029-01-02T15:45:00+05:30') })
  await page.route('**/*', (route) => {
    const request = route.request()
    const path = new URL(request.url()).pathname
    const data = ['fetch', 'xhr'].includes(request.resourceType())
    if (!data || /^\/(src|node_modules|@)/.test(path)) return route.fallback()
    return route.fulfill(json({ status: 'error', message: 'Not available in this test' }, 404))
  })
  await page.routeWebSocket(/socket\.io|127\.0\.0\.1:9/, (socket) => socket.close())
  const answer = (glob: string, body: unknown, status = 200) =>
    page.route(glob, (route) => route.fulfill(json(body, status)))
  await answer('**/auth/session-status', {
    status: 'success',
    logged_in: true,
    authenticated: true,
    broker: 'angel',
    user: 'e2e',
    api_key: 'e2e',
    active_sessions: 1,
  })
  await answer('**/auth/csrf-token', { csrf_token: 'e2e' })
  await answer('**/api/websocket/apikey', { status: 'success', api_key: 'e2e' })
  await answer('**/api/websocket/config', { status: 'success', websocket_url: 'ws://127.0.0.1:9' })
  await answer('**/api/broker/capabilities', {
    status: 'success',
    data: {
      broker_name: 'angel',
      broker_type: 'IN_stock',
      supported_exchanges: ['NSE', 'BSE', 'NFO', 'BFO', 'NSE_INDEX', 'BSE_INDEX'],
      leverage_config: false,
    },
  })
  await answer('**/api/v1/search', {
    status: 'success',
    data: [{ symbol: 'NIFTY', exchange: 'NSE_INDEX', name: 'NIFTY 50', lotsize: 1 }],
  })
  await answer('**/api/v1/expiry', { status: 'success', data: ['02-JAN-29', '09-JAN-29'] })
  const option = (type: string) => ({ symbol: `NIFTY02JAN29${STRIKE}${type}` })
  await answer(
    '**/api/v1/optionchain',
    chainAnswers
      ? {
          status: 'success',
          atm_strike: STRIKE,
          chain: [{ strike: STRIKE, ce: option('CE'), pe: option('PE') }],
        }
      : { status: 'error', message: 'Your broker session has ended. Log in again.' },
    chainAnswers ? 200 : 500
  )
  await page.route('**/api/v1/history', (route) => {
    const { symbol, interval } = route.request().postDataJSON()
    asked.push(`${symbol} ${interval}`)
    return route.fulfill(json({ status: 'success', data: candles(symbol.endsWith('CE'), interval) }))
  })
  await page.goto('/charts')
  return asked
}

async function chooseSynthetic(page: Page) {
  await page.getByRole('button', { name: /symbol search|search symbol|change symbol/i }).first().click()
  await page.getByLabel('Search symbol').fill('NIFTY')
  await page.getByRole('button', { name: /^NIFTY SYNTHETIC/ }).click()
}

test('charts call minus put plus strike from the contracts at the money', async ({ page }) => {
  const asked = await openCharts(page)
  await chooseSynthetic(page)
  await expect(
    page.getByText(`NFO:NIFTY02JAN29${STRIKE}CE-NFO:NIFTY02JAN29${STRIKE}PE+${STRIKE}`).first()
  ).toBeVisible()
  await expect.poll(() => asked.filter((a) => a.includes('NIFTY02JAN29')).length).toBeGreaterThan(1)
  await expect(page.getByText(/^Loading NIFTY SYNTHETIC/)).toHaveCount(0)
  await page.screenshot({ path: 'test-results/synthetic-future.png' })
})

test('says why when the contracts cannot be read', async ({ page }) => {
  await openCharts(page, false)
  await chooseSynthetic(page)
  await expect(page.getByText(/Your broker session has ended/).first()).toBeVisible()
})
