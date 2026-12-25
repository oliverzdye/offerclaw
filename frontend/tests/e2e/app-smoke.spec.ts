import { expect, test } from '@playwright/test'

test.describe('AutoFinder E2E Smoke', () => {
  test.beforeEach(async ({ page }) => {
    await page.goto('/dashboard')
    await expect(page).toHaveTitle('AutoFinder · 日常工作台')
    await expect(page.getByText('AutoFinder', { exact: true })).toBeVisible()
    await expect(page.locator('body')).not.toContainText(/求职|简历|岗位|投递|直聘|猎聘/)
    await page.getByRole('button', { name: '注册账号' }).click()
    await page.getByLabel('邮箱', { exact: true }).fill(`test-${Date.now()}@example.org`)
    await page.getByLabel('密码', { exact: true }).fill('test-password')
    await page.getByRole('button', { name: '注册并登录' }).click()
    await expect(page.getByRole('heading', { name: '工作台' })).toBeVisible()
  })

  test('dashboard shows controls and logout revokes access', async ({ page }) => {
    await expect(page.getByRole('button', { name: '开始新任务' })).toBeVisible()
    await expect(page.getByRole('heading', { name: '实时日志' })).toBeVisible()
    await page.getByRole('button', { name: '退出登录' }).click()
    await expect(page.getByRole('heading', { name: '登录工作台' })).toBeVisible()
    expect((await page.request.get('/api/config')).status()).toBe(401)
  })

  test('configuration persists for the current account', async ({ page }) => {
    await page.goto('/config')
    await page.getByRole('button', { name: '投递配置' }).click()
    await page.getByRole('textbox',{name:'固定招呼语',exact:true}).fill('账号专属招呼语')
    await page.getByRole('button', { name: '保存配置' }).click()
    await expect(page.getByText('配置已更新')).toBeVisible()
    const saved = await page.request.get('/api/config')
    expect((await saved.json()).apply.greeting).toBe('账号专属招呼语')
  })

  test('mobile login fits the viewport', async ({ page }) => {
    await page.setViewportSize({width:390,height:844})
    await expect(page.getByText('日常工作台')).toBeInViewport()
    await expect(page.locator('body')).not.toHaveText(/求职|简历|岗位|投递|直聘|猎聘/, { useInnerText: true })
    const email = await page.locator('header span[title]').innerText()
    await page.getByRole('button', { name: '退出登录' }).click()
    await page.getByLabel('邮箱', {exact:true}).fill(email)
    await page.getByLabel('密码', {exact:true}).fill('test-password')
    expect(await page.evaluate(() => document.documentElement.scrollWidth)).toBe(390)
    await page.getByRole('button', {name:'登录', exact:true}).click()
    await expect(page.getByRole('heading', { name: '工作台' })).toBeVisible()
    await expect(page.getByRole('button', { name: '退出登录' })).toBeInViewport()
  })

  test('history page loads and supports detail modal', async ({ page }) => {
    await page.goto('/history')
    await expect(page.getByRole('heading', { name: '历史记录' })).toBeVisible()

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

test('first setup, mobile review and history', async ({page}) => {
  await page.setViewportSize({width:390,height:844})
  await page.request.post('/api/auth/register', {data:{email:`mobile-${Date.now()}@example.org`, password:'test-password'}})
  await page.goto('/dashboard')
  await expect(page.getByRole('button',{name:'开始新任务'})).toBeDisabled()
  await page.locator('a[href*="add=1"]').click()
  await page.getByLabel('职位名称').fill('前端开发')
  await page.getByLabel('城市',{exact:true}).fill('上海')
  await page.getByRole('button',{name:'确认添加'}).click()
  await page.getByRole('link',{name:/已保存.*返回工作台/}).click()
  await expect(page.getByRole('combobox',{name:'本轮搜索方案'})).toContainText('前端开发 · 上海')
  await expect(page.getByRole('button',{name:'开始新任务'})).toBeEnabled()
  const record = {id:1,job_title:'前端开发',company:'测试公司',salary:'12-20K',score:80,status:'pending',applied_at:'2026-12-22 11:30:00'}
  await page.route('**/api/review/pending*', route=>route.fulfill({json:{records:[record],total:1}}))
  await page.route('**/api/records?*', route=>route.fulfill({json:{records:[record],total:1,total_pages:1}}))
  for (const path of ['/dashboard','/config','/review','/history']) {
    await page.goto(path)
    await expect(page.locator('nav')).toBeVisible()
    if (path === '/config') await expect(page.locator('input[placeholder="岗位名称"]')).toBeVisible()
    if (path === '/review' || path === '/history') {
      await expect(page.getByText('测试公司')).toBeVisible()
      await page.locator('tbody button').first().click()
      await expect(page.getByRole('dialog')).toBeVisible()
      await page.keyboard.press('Escape')
      await expect(page.getByRole('dialog')).toHaveCount(0)
    }
    expect(await page.evaluate(()=>document.documentElement.scrollWidth),path).toBe(390)
  }
})

test('upload keeps unsaved fields and lets the user enable simulation', async ({page}) => {
  await page.request.post('/api/auth/register',{data:{email:`upload-${Date.now()}@example.org`,password:'test-password'}})
  await page.goto('/config')
  await page.getByRole('button',{name:'投递配置'}).click()
  await page.getByRole('textbox',{name:'固定招呼语',exact:true}).fill('保留草稿')
  await page.getByRole('checkbox',{name:/模拟投递/}).check()
  await page.locator('input[type=file]').setInputFiles({name:'测试.pdf',mimeType:'application/pdf',buffer:Buffer.from('test')})
  await expect(page.getByText(/简历上传成功/)).toBeVisible()
  await expect(page.getByRole('textbox',{name:'固定招呼语',exact:true})).toHaveValue('保留草稿')
  await page.getByRole('button',{name:'保存配置'}).click()
  await expect(page.getByText('配置已更新')).toBeVisible()
  const cfg = await (await page.request.get('/api/config')).json()
  expect(cfg.apply.dry_run).toBe(true)
  expect(cfg.apply.resume_file).toContain('测试.pdf')
})
