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

/** Two sessions of candles: the price swings through each day. */
function candles(interval: string) {
  const step = SECONDS[interval] ?? 300
  return ['2029-01-01', '2029-01-02'].flatMap((day) => {
    const open = Math.floor(Date.parse(`${day}T09:15:00+05:30`) / 1000)
    return Array.from({ length: Math.ceil((375 * 60) / step) }, (_, i) => {
      const at = (n: number) => 26230 + 60 * Math.sin((n * step) / 3600)
      const [first, last] = [at(i), at(i + 1)]
      return {
        timestamp: open + i * step,
        open: first,
        high: Math.max(first, last) + 4,
        low: Math.min(first, last) - 4,
        close: last,
        volume: 100,
      }
    })
  })
}

async function openCharts(page: Page, failure?: string) {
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
  await page.route('**/charts/api/synthetic?*', (route) => {
    const query = new URL(route.request().url()).searchParams
    const interval = query.get('interval') ?? ''
    asked.push(`${query.get('underlying')} ${interval}`)
    if (failure) return route.fulfill(json({ status: 'error', message: failure }, 503))
    return route.fulfill(
      json({
        status: 'success',
        data: candles(interval),
        contracts: {
          exchange: 'NFO',
          expiry: '02JAN29',
          strike: STRIKE,
          call: `NIFTY02JAN29${STRIKE}CE`,
          put: `NIFTY02JAN29${STRIKE}PE`,
        },
      })
    )
  })
  await page.goto('/charts')
  return asked
}

async function chooseSynthetic(page: Page) {
  await page.getByRole('button', { name: /symbol search|search symbol|change symbol/i }).first().click()
  await page.getByLabel('Search symbol').fill('NIFTY')
  await page.getByRole('button', { name: /^NIFTY SYNTHETIC/ }).click()
}

test('charts a synthetic future by its name and says what it is made of', async ({ page }) => {
  const asked = await openCharts(page)
  await chooseSynthetic(page)
  await expect(page.getByText(`Call - put + ${STRIKE}, 02JAN29 (no trading)`)).toBeVisible()
  await expect(page.getByRole('button', { name: /NIFTY SYNTHETIC/ }).first()).toBeVisible()
  expect(asked[0]).toMatch(/^NIFTY /)
  await expect(page.getByText(/^Loading NIFTY SYNTHETIC/)).toHaveCount(0)
  await page.screenshot({ path: 'test-results/synthetic-future.png' })
})

test('is still charted after the page is loaded again', async ({ page }) => {
  await openCharts(page)
  await chooseSynthetic(page)
  await expect(page.getByText(/Call - put/)).toBeVisible()
  await page.reload()
  await expect(page.getByText(/Call - put/)).toBeVisible()
})

test('says why when the candles cannot be worked out', async ({ page }) => {
  await openCharts(page, 'Your broker did not send the price of NIFTY. Try again in a moment.')
  await chooseSynthetic(page)
  await expect(page.getByText(/did not send the price of NIFTY/).first()).toBeVisible()
})
