import { expect, test } from '@playwright/test'

const backendBaseURL = 'http://127.0.0.1:8000'

test.describe('OfferClaw E2E Smoke', () => {
  test('dashboard renders task controls and review panel', async ({ page }) => {
    await page.goto('/dashboard')

    await expect(page.getByRole('heading', { name: '工作台' })).toBeVisible()
    await expect(page.getByRole('button', { name: '启动任务' })).toBeVisible()
    await expect(page.getByRole('heading', { name: '实时日志' })).toBeVisible()
    await expect(page.getByRole('heading', { name: '候选处理中心' })).toBeVisible()
    await expect(page.getByText('待确认列表')).toBeVisible()
  })

  test('config page can save and restore city name', async ({ page, request }) => {
    const originalConfig = await request.get(`${backendBaseURL}/api/config`)
    expect(originalConfig.ok()).toBeTruthy()
    const original = await originalConfig.json()

    const nextCityName = `北京-E2E-${Date.now()}`
    try {
      await page.goto('/config')
      await expect(page.getByRole('heading', { name: '系统配置' })).toBeVisible()

      const cityNameInput = page
        .locator('label:has-text("城市名称")')
        .locator('xpath=following-sibling::input[1]')
      await cityNameInput.fill(nextCityName)
      await page.getByRole('button', { name: '保存配置' }).click()

      await expect(page.getByText(/配置已(更新|保存)/)).toBeVisible()

      const latestConfigResp = await request.get(`${backendBaseURL}/api/config`)
      expect(latestConfigResp.ok()).toBeTruthy()
      const latest = await latestConfigResp.json()
      expect(latest.search.city_name).toBe(nextCityName)
    } finally {
      const restoreResp = await request.put(`${backendBaseURL}/api/config`, { data: { config: original } })
      expect(restoreResp.ok()).toBeTruthy()
    }
  })

  test('history page loads and supports detail modal', async ({ page }) => {
    await page.goto('/history')
    await expect(page.getByRole('heading', { name: '投递记录' })).toBeVisible()

    const emptyState = page.getByText('暂无记录')
    const detailButtons = page.locator('tbody button:has(svg)')
    const detailButtonCount = await detailButtons.count()

    if (detailButtonCount === 0) {
      await expect(emptyState).toBeVisible()
      return
    }

    await detailButtons.first().click()
    await expect(page.getByRole('heading', { name: '投递详情' })).toBeVisible()
    await page
      .locator('h3:has-text("投递详情")')
      .locator('xpath=../button')
      .click()
    await expect(page.getByRole('heading', { name: '投递详情' })).toHaveCount(0)
  })
})
