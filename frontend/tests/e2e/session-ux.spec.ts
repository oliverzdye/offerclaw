import { expect, test, type BrowserContext } from '@playwright/test'
import { build } from 'vite'

// Compile the gateway variant in memory. The mock origin never receives real
// account data and this suite cannot overwrite an existing deployment build.
const root = 'https://mistfold.test/mistfold/'
const assets = new Map<string, { contentType: string, body: string | Buffer }>()
test.beforeAll(async () => {
  const output = await build({
    base: '/mistfold/', logLevel: 'error',
    define: {
      'import.meta.env.VITE_CLOUD_APPLY_UNAVAILABLE': JSON.stringify('true'),
      'import.meta.env.VITE_LIEPIN_ONLY': JSON.stringify('true'),
    },
    build: { write: false },
  })
  if (Array.isArray(output) || !('output' in output)) throw new Error('Missing browser bundle')
  for (const item of output.output) {
    const contentType = item.fileName.endsWith('.js') ? 'text/javascript'
      : item.fileName.endsWith('.css') ? 'text/css' : 'text/html'
    const body = item.type === 'chunk' ? item.code : Buffer.from(item.source)
    assets.set(item.fileName, { contentType, body })
  }
})

async function gateway(context: BrowserContext) {
  const state = {
    marker: 'a'.repeat(32), signedIn: true, brokenRoot: false, documents: 0,
    requests: [] as { method: string; endpoint: string; view?: string }[],
    writes: [] as string[],
  }
  await context.route('**/*', route => {
    const req = route.request()
    if (!req.url().startsWith(root)) return route.abort()
    const path = req.url().slice(root.length).split('?')[0]
    const view = req.headers()['x-mistfold-view']
    if (req.isNavigationRequest()) {
      state.documents++
      if (!path && !state.signedIn && !state.brokenRoot) {
        return route.fulfill({ contentType: 'text/html; charset=utf-8', body: '<meta charset="utf-8"><h1>登录工作台</h1>' })
      }
      return route.fulfill(assets.get('index.html')!)
    }
    if (!path.startsWith('api/')) {
      expect(view).toBeUndefined()
      return route.fulfill(assets.get(path) || { status: 204 })
    }
    const endpoint = path.slice(4)
    state.requests.push({ method: req.method(), endpoint, view })
    if (!state.signedIn || (view && view !== state.marker)) return route.fulfill({ status: 401 })
    if (req.method() !== 'GET') state.writes.push(endpoint)
    const label = state.marker.slice(0, 1) || '旧版'
    const greeting = '招呼语-' + label
    const config = {
      search: { job_presets: [{ id:'one', name:'方案-' + label, city_name:'上海', keywords:'设计' }] },
      apply: { dry_run:true, require_confirmation:true, greeting, daily_limit:5, min_score:20,
        delay_between:{min:5,max:10}, ai:{enabled:false}, resume_file:'', auto_greet:false },
      filter: { salary_range:{min:0,max:0}, experience:{min:0,max:10}, education:[],
        keywords:{required:[], preferred:[], exclude:[]} },
    }
    if (endpoint === 'auth/me') return route.fulfill({
      headers: state.marker ? { 'X-Mistfold-Session': state.marker } : {},
      json: { external: true, email:'private@example.org', account: state.marker ? 'abc'.indexOf(label) + 1 : undefined },
    })
    if (endpoint === 'config') return route.fulfill({ json: config })
    if (endpoint === 'overview') return route.fulfill({ json: { days:[], totals:{}, recent:[] } })
    return route.fulfill({ json: { task_phase:'idle', pending_review_count:0 } })
  })
  return state
}

test('a stale tab cannot submit its draft to a new account, even without a broadcast', async ({ page, context }) => {
  const gatewayState = await gateway(context)
  await page.goto(root + 'config?tab=apply')
  const greeting = page.getByRole('textbox', { name:'固定招呼语' })
  await expect(greeting).toHaveValue('招呼语-a')
  await expect(page.locator('.account-id span')).toHaveText('账号 1')
  await expect(page.locator('body')).not.toContainText('private@example.org')
  await greeting.fill('甲账号私有草稿')
  gatewayState.marker = 'b'.repeat(32)
  await page.getByRole('button', { name:'保存配置' }).click()
  await expect(page.getByRole('combobox', { name:'本轮搜索方案' })).toContainText('方案-b')
  expect(gatewayState.requests).toContainEqual({ method:'PATCH', endpoint:'config', view:'a'.repeat(32) })
  expect(gatewayState.writes).toEqual([])
  await page.getByRole('navigation').getByText('系统配置').click()
  await page.getByRole('button', { name:'投递配置' }).click()
  await expect(greeting).toHaveValue('招呼语-b')
  await expect(page.locator('.account-id span')).toHaveText('账号 2')
  gatewayState.marker = 'c'.repeat(32)
  await page.evaluate(() => window.dispatchEvent(new Event('focus')))
  await expect(page.getByRole('combobox', { name:'本轮搜索方案' })).toContainText('方案-c')
  await expect(page.locator('.account-id span')).toHaveText('账号 3')
  expect(gatewayState.requests).toContainEqual({ method:'GET', endpoint:'auth/me', view:'b'.repeat(32) })
  expect(gatewayState.requests.filter(req => req.endpoint !== 'auth/me').every(req => !!req.view)).toBe(true)
})

test('a gateway account change is consumed once and refreshes other tabs', async ({ page, context }) => {
  const state = await gateway(context)
  await page.goto(root + 'config?tab=apply')
  await expect(page.getByRole('textbox', { name:'固定招呼语' })).toHaveValue('招呼语-a')
  const other = await context.newPage()
  state.marker = 'b'.repeat(32)
  await context.addCookies([{ name: 'mistfold_account_changed', value:'1', domain:'mistfold.test', path:'/mistfold/', secure:true }])
  await other.goto(root)
  await expect(page).toHaveURL(root + 'dashboard')
  await page.bringToFront()
  await expect(page.getByRole('combobox', { name:'本轮搜索方案' })).toContainText('方案-b')
  expect((await context.cookies()).find(c => c.name === 'mistfold_account_changed')).toBeUndefined()
  expect(state.documents).toBe(3)
})

test('a mobile tab conceals its plan options until the current account is rechecked', async ({ page, context }) => {
  const state = await gateway(context)
  await page.setViewportSize({ width:390, height:844 })
  await page.goto(root + 'dashboard')
  const plans = page.getByRole('combobox', { name:'本轮搜索方案' })
  await plans.click()
  await expect(page.getByRole('option')).toContainText('方案-a')
  await page.evaluate(() => {
    Object.defineProperty(document, 'hidden', { configurable:true, value:true })
    document.dispatchEvent(new Event('visibilitychange'))
  })
  await expect(page.getByRole('option')).toHaveCount(0)
  await expect(plans).toBeHidden()
  state.marker = 'b'.repeat(32)
  await page.evaluate(() => {
    Reflect.deleteProperty(document, 'hidden')
    document.dispatchEvent(new Event('visibilitychange'))
  })
  await expect(plans).toContainText('方案-b')
  await expect(page.getByRole('option')).toHaveCount(0)
  expect(await page.evaluate(() => document.documentElement.scrollWidth)).toBe(390)
})

test('signed-out users reach the gateway and a persistent 401 cannot loop', async ({ page, context }) => {
  const state = await gateway(context)
  state.signedIn = false
  await page.goto(root + 'history')
  await expect(page.getByRole('heading', { name:'登录工作台' })).toBeVisible()
  expect(state.documents).toBe(2)
  state.brokenRoot = true
  await page.goto(root)
  await expect(page.getByRole('link', { name:/重新进入工作台/ })).toBeVisible()
  expect(state.documents).toBe(3)
})

test('legacy previews work without a session header and ordinary requests remain untouched', async ({ page, context }) => {
  const state = await gateway(context)
  state.marker = ''
  await page.goto(root + 'dashboard')
  await expect(page.getByRole('combobox', { name:'本轮搜索方案' })).toContainText('方案-旧版')
  await expect(page.locator('.account-id span')).toHaveText('我的账号')
  await page.evaluate(() => document.dispatchEvent(new Event('visibilitychange')))
  await expect.poll(() => state.requests.filter(req => req.endpoint === 'auth/me').length).toBeGreaterThan(1)
  expect(state.requests.every(req => !req.view)).toBe(true)
})
