import { expect, test, type Page } from '@playwright/test'

const presets = [
  { id: 'default', name: '产品设计', keywords: '产品设计', city_name: '北京' },
  { id: 'other', name: '交互设计', keywords: '交互设计', city_name: '杭州' },
]

test.beforeEach(async ({ page }) => {
  const registration = await page.request.post('/api/auth/register', { data: {
    email: `settings-${Date.now()}@example.org`, password: 'test-password',
  } })
  expect(registration.ok()).toBeTruthy()
})

async function setup(page: Page) {
  const response = await page.request.put('/api/config/jobs', {
    data: { job_presets: presets, default_job_preset_id: presets[0].id },
  })
  expect(response.ok()).toBeTruthy()
}

test('first plan guides the user back to an invalid field and retries without a duplicate', async ({ page }) => {
  await page.setViewportSize({ width: 390, height: 844 })
  let attempts = 0
  await page.route('**/api/config/jobs', route => {
    attempts++
    return attempts === 1 ? route.fulfill({ status: 503 }) : route.continue()
  })
  await page.goto('/config?add=1')
  const add = page.getByRole('button', { name: '确认添加' })
  await add.click()
  await expect(page.getByLabel('职位名称', { exact: true })).toBeFocused()
  await page.getByLabel('搜索关键词', { exact: true }).fill('交互设计，产品设计、交互设计')
  const city = page.getByLabel('城市', { exact: true })
  await city.fill('杭州、上海')
  await add.click()
  await expect(city).toBeFocused()
  await expect(city).toHaveAccessibleDescription(/一个城市/)
  expect(attempts).toBe(0)
  await city.fill('杭州')
  await add.click()
  await expect(page.getByText('暂时无法保存，修改已保留。')).toBeVisible()
  await page.getByRole('button', { name: '重试保存' }).click()
  const back = page.getByRole('link', { name: /方案已保存，返回工作台/ })
  await expect(back).toBeVisible()
  await page.getByRole('button', { name: '添加方案' }).click()
  await expect(city).toHaveValue('杭州')
  await expect(back).toHaveCount(0)
  await page.getByRole('button', { name: '取消', exact: true }).click()
  await back.click()
  await expect(page.getByRole('combobox', { name: '本轮搜索方案' })).toHaveText('交互设计 · 杭州')
  expect(attempts).toBe(2)
  const { search } = await (await page.request.get('/api/config')).json()
  expect(search.job_presets).toMatchObject([{ name: '交互设计', keywords: '交互设计\n产品设计', city_name: '杭州' }])
})

test('an unfinished plan edit cannot prevent switching to simulation', async ({ page }) => {
  await setup(page)
  await page.setViewportSize({ width: 320, height: 568 })
  await page.goto('/config')
  await page.getByLabel('方案 1 的城市').clear()
  await page.getByRole('button', { name: '投递配置' }).click()
  await page.getByRole('checkbox', { name: '模拟投递' }).check()
  await expect(page.getByText(/已保存的设置为真实投递/)).toBeVisible()
  const save = page.getByRole('button', { name: '保存配置' })
  await expect(save).toBeInViewport()
  await save.click()
  await expect(page.getByText('配置已更新')).toBeVisible()
  await expect(page.getByText(/已保存的设置为真实投递/)).toHaveCount(0)
  const config = await (await page.request.get('/api/config')).json()
  expect(config.apply.dry_run).toBe(true)
  expect(config.search.job_presets).toMatchObject(presets)
  await page.getByRole('button', { name: '搜索设置' }).click()
  await expect(page.getByLabel('方案 1 的城市')).toHaveValue('')
  expect(await page.evaluate(() => document.documentElement.scrollWidth)).toBe(320)
})

test('saving a greeting preserves independent changes and returns to the selected plan', async ({ page }) => {
  await setup(page)
  await page.goto('/config?tab=apply&preset=other')
  await page.getByRole('textbox', { name: '固定招呼语', exact: true }).fill('新的招呼语')
  // The same account makes changes elsewhere while this page is still editing.
  const config = await (await page.request.get('/api/config')).json()
  config.apply.dry_run = true
  config.apply.daily_limit = 4
  config.filter.salary_range = { min: 15, max: 25 }
  config.search.job_presets[1].city_name = '上海'
  expect((await page.request.put('/api/config', { data: { config } })).ok()).toBeTruthy()
  const uploaded = await page.request.post('/api/resume/upload', {
    multipart: { file: { name: '新简历.pdf', mimeType: 'application/pdf', buffer: Buffer.from('test') } },
  })
  expect(uploaded.ok()).toBeTruthy()
  await page.getByRole('button', { name: '筛选规则' }).click()
  const request = page.waitForRequest(req => req.url().endsWith('/api/config') && req.method() === 'PATCH')
  await page.getByRole('button', { name: '保存配置' }).click()
  expect((await request).postDataJSON()).toEqual({ config: { apply: { greeting: '新的招呼语' } } })
  await expect(page.getByRole('spinbutton', { name: '期望月薪（千元）下限' })).toHaveValue('15')
  await page.getByRole('button', { name: '投递配置' }).click()
  await expect(page.getByRole('checkbox', { name: '模拟投递' })).toBeChecked()
  await expect(page.getByText('新简历.pdf')).toBeVisible()
  await page.getByRole('link', { name: '返回工作台', exact: true }).click()
  await expect(page.getByRole('combobox', { name: '本轮搜索方案' })).toHaveText('交互设计 · 上海')
  const { apply, filter } = await (await page.request.get('/api/config')).json()
  expect(apply).toMatchObject({ greeting: '新的招呼语', dry_run: true, daily_limit: 4, resume_file: (await uploaded.json()).resume_file })
  expect(filter.salary_range).toEqual({ min: 15, max: 25 })
})

test('a slow save preserves later edits and only updates one end of a range', async ({ page }) => {
  await page.goto('/config?tab=filter')
  const min = page.getByRole('spinbutton', { name: '期望月薪（千元）下限' })
  const max = page.getByRole('spinbutton', { name: '期望月薪（千元）上限' })
  await min.fill('15')
  let finish!: () => void
  const gate = new Promise<void>(resolve => { finish = resolve })
  await page.route('**/api/config', async route => {
    if (route.request().method() === 'PATCH') await gate
    await route.continue()
  })
  const save = page.getByRole('button', { name: '保存配置' })
  const request = page.waitForRequest(req => req.method() === 'PATCH')
  await save.click()
  expect((await request).postDataJSON()).toEqual({ config: { filter: { salary_range: { min: 15 } } } })
  await max.fill('25')
  finish()
  await expect(save).toBeEnabled()
  await expect(max).toHaveValue('25')
  await save.click()
  await expect(page.getByText('配置已更新')).toBeVisible()
  const { filter } = await (await page.request.get('/api/config')).json()
  expect(filter.salary_range).toEqual({ min: 15, max: 25 })
})
