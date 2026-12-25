import { expect, test, type Page } from '@playwright/test'

const presets = [
  {id:'a',name:'产品设计',keywords:'产品设计',city_name:'上海'},
  {id:'b',name:'用户体验',keywords:'用户体验',city_name:'杭州'},
]

async function prepare(page: Page) {
  const account = await page.request.post('/api/auth/register', { data: {
    email:'journey-' + Date.now() + '@example.org', password:'test-password',
  }})
  expect(account.ok()).toBeTruthy()
  const saved = await page.request.put('/api/config/jobs', {data:{job_presets:presets,default_job_preset_id:'a'}})
  expect(saved.ok()).toBeTruthy()
}

test('shortcut and keyboard selection only prepare a task, direct submission requires a separate confirmation', async ({page}) => {
  await prepare(page)
  const config = await (await page.request.get('/api/config')).json()
  config.apply.require_confirmation = false
  config.apply.dry_run = false
  await page.route('**/api/config', r=>r.fulfill({json:config}))
  const starts: unknown[] = []
  await page.route('**/api/task/start', r=>{
    starts.push(r.request().postDataJSON())
    return r.fulfill({json:{success:true}})
  })
  await page.goto('/dashboard')
  const plan = page.getByRole('combobox',{name:'本轮搜索方案'})
  await expect(plan).toContainText('上海')
  await plan.focus()
  await page.keyboard.press('End')
  await page.keyboard.press('Escape')
  await expect(plan).toContainText('上海')
  await page.keyboard.press('Control+k')
  const search = page.getByRole('combobox',{name:'搜索页面或方案'})
  await search.fill('杭州')
  await expect(page.getByRole('option')).toContainText('用户体验')
  await search.press('Enter')
  await expect(plan).toContainText('杭州')
  const start = page.getByRole('button',{name:'开始新任务'})
  await start.click()
  const dialog = page.getByRole('dialog')
  await expect(dialog).toContainText('杭州 · 用户体验')
  await page.keyboard.press('Escape')
  await expect(start).toBeFocused()
  expect(starts).toEqual([])
  await start.click()
  await dialog.getByRole('button',{name:'确认投递'}).click()
  await expect.poll(()=>starts.length).toEqual(1)
  expect(starts[0]).toMatchObject({job_preset_id:'b',city:'杭州',review_first:false,dry_run:false})
})

test('overview links preserve the selected date and open the correct detail on mobile',async ({page})=>{
  await prepare(page)
  await page.setViewportSize({width:390,height:844})
  const row={id:38,job_title:'产品设计',company:'示例公司',salary:'20-25K',score:80,status:'success',applied_at:'2026-01-07 09:30:00'}
  const days=Array.from({length:7},(_,i)=>({date:'2026-01-0'+(i+1),success:i===6?1:0,failed:0,dry_run:0}))
  await page.route('**/api/overview',r=>r.fulfill({json:{days,today:'2026-01-07',totals:{pending:0,success:1,failed:0,dry_run:0,approved:0},recent:[row]}}))
  await page.route('**/api/records?*',r=>r.fulfill({json:{records:[row],total:1,total_pages:1}}))
  await page.goto('/dashboard')
  await page.getByRole('link',{name:/今日成功/}).click()
  await expect(page).toHaveURL(/status=success&date=2026-01-07/)
  await page.goBack()
  await page.getByRole('link',{name:/示例公司/}).click()
  await expect(page.getByRole('dialog')).toContainText('示例公司')
  await page.keyboard.press('Escape')
  await expect(page).toHaveURL(/history\?date=2026-01-07&status=success$/)
  await page.goBack()
  await page.getByRole('link',{name:/2026-01-03/}).click()
  await expect(page).toHaveURL(/history\?date=2026-01-03$/)
})

test('a failed status check blocks launch, retry restores the current task', async ({page})=>{
  await prepare(page)
  const stats = await (await page.request.get('/api/stats')).json()
  let unavailable = true
  await page.route('**/api/stats',r=>unavailable ? r.fulfill({status:503}) : r.fulfill({json:{...stats,task_running:true,waiting_for_login:true}}))
  await page.goto('/dashboard')
  await expect(page.getByRole('button',{name:'开始新任务'})).toBeDisabled()
  unavailable=false
  await page.getByRole('button',{name:'重试',exact:true}).click()
  await expect(page.getByRole('button',{name:'已登录，继续'})).toBeVisible()
  await page.getByRole('button',{name:'停止任务'}).click()
  await expect(page.getByRole('dialog')).toContainText('已经提交的内容无法撤回')
  await page.getByRole('button',{name:'取消'}).click()
  await expect(page.getByRole('button',{name:'已登录，继续'})).toBeVisible()
})

test('mobile preview confines navigation and dialogs to the phone viewport',async ({page})=>{
  await prepare(page)
  await page.setViewportSize({width:1350,height:930})
  await page.goto('/mobile.html')
  const mobile = page.frameLocator('iframe')
  await mobile.getByRole('button',{name:'使用指南'}).click()
  await expect(mobile.getByRole('dialog')).toBeVisible()
  await expect(page.locator('iframe')).toHaveCSS('width','390px')
  await expect(page.locator('iframe')).toHaveCSS('height','844px')
  await page.setViewportSize({width:320,height:568})
  await expect(page.locator('iframe')).toHaveCSS('width','320px')
  await expect(mobile.getByRole('button',{name:'关闭',exact:true})).toBeInViewport()
  await page.keyboard.press('Escape')
  await expect(mobile.getByRole('dialog')).toHaveCount(0)
  await expect(mobile.getByRole('navigation')).toBeInViewport()
  expect(await page.evaluate(()=>document.documentElement.scrollHeight)).toBe(568)
})
