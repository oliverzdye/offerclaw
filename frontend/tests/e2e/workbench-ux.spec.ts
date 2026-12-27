import { expect, test, type Page } from '@playwright/test'

const presets = [
  { id:'a', name:'产品设计', keywords:'产品设计', city_name:'上海' },
  { id:'b', name:'设计主管', keywords:'交互设计\n用户体验', city_name:'杭州' },
]
const current = {
  task_phase:'idle', current_platform:'liepin', task_running:false, pending_review_count:0,
  current_session_success_count:0, resumable_approved_count:0, unconfirmed_count:0,
}
const today = '2026-12-27'
const blank = { today, days:[], totals:{pending:0,success:0,failed:0}, recent:[] }

async function fixture(page: Page, stats: object = current, overview: object = blank) {
  const writes: string[] = []
  await page.routeWebSocket('**/ws/logs', () => {})
  await page.route('**/api/**', route => {
    const request = route.request()
    const url = new URL(request.url())
    if (request.method() !== 'GET') {
      writes.push(url.pathname)
      return route.fulfill({ status:409, json:{detail:'筛选或投递设置已变化，请刷新后重新确认'} })
    }
    const response: Record<string, object> = {
      '/api/auth/me': { email:'workbench@example.org' },
      '/api/config': {
        search: { job_presets:presets, default_job_preset_id:'a' },
        filter: { salary_range:{min:12,max:0}, keywords:{required:[],preferred:[],exclude:['实习']} },
        apply: { require_confirmation:true, min_score:80, dry_run:false, daily_limit:5, resume_file:'' },
      },
      '/api/stats': stats, '/api/overview': overview, '/api/task/status': { logs:[] },
      '/api/records': { records:[], total:0, page:1, total_pages:0 },
    }
    return route.fulfill({json: response[url.pathname] || {}})
  })
  return writes
}

test('desktop and mobile navigation show the full pending review count', async ({page}) => {
  await fixture(page, {...current, pending_review_count:1234})
  await page.goto('/dashboard')
  const review = page.getByRole('navigation').getByRole('link', {name:/待确认/})
  for (const width of [1366,390,320]) {
    await page.setViewportSize({width,height:844})
    await expect(review.locator('small')).toHaveText('1234')
    await expect(review.locator('small')).toBeVisible()
  }
})

test('keyword jump, conditions and channel survive a round trip without starting a task', async ({page}) => {
  const writes = await fixture(page)
  for (const width of [1366,390,320]) {
    await page.setViewportSize({width,height: width === 320 ? 568 : 844})
    await page.goto('/dashboard')
    await page.getByRole('button',{name:'快速前往'}).click()
    const find = page.getByRole('combobox',{name:'搜索页面或方案'})
    await find.fill('交互设计')
    await expect(page.getByRole('option')).toHaveText('设计主管 · 杭州')
    await find.press('Enter')
    const channel = page.getByRole('combobox',{name:'选择渠道'})
    await channel.click()
    await page.getByRole('option',{name:'BS'}).click()
    await page.getByRole('navigation').getByRole('link',{name:'历史记录'}).click()
    await expect(page.getByRole('heading',{name:'历史记录'})).toBeVisible()
    await page.getByRole('navigation').getByRole('link',{name:'工作台'}).click()
    await expect(channel).toHaveText('BS')
    await expect(page.getByRole('combobox',{name:'本轮搜索方案'})).toHaveText('设计主管 · 杭州')
    await expect(page.getByRole('link',{name:'编辑当前方案'})).toHaveAttribute('href','/config?preset=b')
    await expect(page.locator('.launch-warning')).toContainText('初评最高 75 分')
    await expect(page.getByRole('link',{name:'上传简历或调低分数'})).toHaveAttribute('href','/config?tab=apply&preset=b')
    await page.locator('.search-summary summary').click()
    await expect(page.locator('.search-summary')).toContainText('交互设计、用户体验')
    await expect(page.getByRole('link',{name:'调整筛选规则'})).toHaveAttribute('href','/config?tab=filter&preset=b')
    expect(await page.evaluate(() => document.documentElement.scrollWidth)).toBe(width)
  }
  expect(writes).toEqual([])
})

test('LP interruptions require explicit confirmation before replacing the previous search', async ({page}) => {
  const writes = await fixture(page,{...current,task_phase:'interrupted',interrupted_task_resumable:true})
  await page.goto('/dashboard')
  const start = page.getByRole('button',{name:'开始新任务',exact:true})
  await start.click()
  const prompt = page.getByRole('dialog')
  await expect(prompt).toContainText('替换上次 LP 任务的进度')
  await prompt.getByRole('button',{name:'取消'}).click()
  expect(writes).toEqual([])
  await start.click()
  await prompt.getByRole('button',{name:'开始新任务'}).click()
  await expect(page.getByRole('alert')).toContainText('请刷新工作台')
  expect(writes).toEqual(['/api/task/start'])
})

test('dashboard separates LP results, earlier pending jobs and daily history scopes', async ({page}) => {
  const stats = {...current,task_phase:'review_pending',pending_review_count:5,latest_pending_review_count:2,
    last_delivery_counts:{success:1,failed:0,dry_run:0,skipped:0,unconfirmed:0}}
  const overview = {...blank, days:[{date:today,success:1,failed:2,dry_run:3,unconfirmed:4}],
    totals:{pending:5,success:1,failed:2,unconfirmed:4},
    recent:[{id:21,status:'pending',company:'甲公司',job_title:'产品经理',applied_at:today+' 16:01:10'}]}
  const writes = await fixture(page, stats, overview)
  await page.setViewportSize({width:390,height:844})
  await page.goto('/dashboard')
  await expect(page.getByRole('heading',{name:'本轮 LP 投递结果'})).toBeVisible()
  await expect(page.locator('.launch')).not.toContainText('招呼语已发出')
  await expect(page.getByRole('link',{name:'查看成功记录'})).toHaveAttribute('href','/history?platform=LP&status=success')
  await expect(page.getByRole('link',{name:/还有 3 个来自/})).toHaveAttribute('href','/review')
  await expect(page.getByRole('link',{name:'查看本轮待确认'})).toHaveAttribute('href','/review?scope=current')
  await expect(page.getByRole('link',{name:/甲公司/})).toHaveAttribute('href','/review?record=21')
  const chart = page.locator('.desk-week')
  const day = chart.getByRole('link')
  await expect(day).toHaveAttribute('href','/history?date='+today+'&status=outcomes')
  await expect(day.locator('b')).toHaveText('10')
  await chart.getByRole('button',{name:'待核实'}).click()
  await expect(day.locator('b')).toHaveText('4')
  await expect(day).toHaveAttribute('href','/history?date='+today+'&status=unconfirmed')
  await chart.getByRole('button',{name:'全部'}).click()
  await day.click()
  await page.getByRole('button',{name:'查看当天全部状态'}).click()
  await expect(page).toHaveURL('/history?date='+today)
  expect(writes).toEqual([])
})

test('after interrupted LP delivery the primary action is reconciliation, never automatic retry', async ({page}) => {
  const stats = {...current,task_phase:'interrupted',task_message:'请查看发送结果。',unconfirmed_count:3,delivery_check_id:28,
    resumable_approved_count:2,interrupted_task_resumable:false}
  const writes = await fixture(page,stats)
  await page.route('**/api/records/28', route => route.fulfill({json:{
    id:28, job_title:'体验设计主管', company:'示例团队', job_url:'https://www.liepin.com/job/28.shtml',
    status:'unconfirmed', applied_at:'2026-12-27 17:08:00',
  }}))
  await page.goto('/dashboard')
  const panel = page.locator('.launch')
  await expect(panel.getByRole('heading',{name:'上次发送结果待核实'})).toBeVisible()
  await expect(panel).toContainText('请在 LP 核对投递记录')
  await expect(panel.getByRole('button',{name:'恢复中断任务'})).toHaveCount(0)
  await panel.getByRole('link',{name:'核实投递记录'}).click()
  await expect(page).toHaveURL('/history?status=unconfirmed&record=28')
  await expect(page.getByRole('dialog',{name:'投递详情'})).toContainText('体验设计主管')
  expect(writes).toEqual([])
})

test('a slow status check is not continuously superseded by polling', async ({page}) => {
  await page.clock.install()
  await fixture(page)
  let finish!: () => void
  const blocked = new Promise<void>(resolve => { finish = resolve })
  let requests = 0
  await page.route('**/api/stats', async route => {
    requests++
    await blocked
    await route.fulfill({json:{...current,task_phase:'paused',task_running:true,task_paused:true}})
  })
  await page.goto('/history')
  await expect(page.locator('.phase-label')).toHaveText('正在更新')
  await expect.poll(() => requests).toBeGreaterThan(0)
  const initial = requests
  await page.clock.fastForward(6000)
  finish()
  await expect(page.locator('.phase-label')).toHaveText('任务已暂停')
  expect(requests).toBe(initial)
  await page.setViewportSize({width:390,height:844})
  await expect(page.getByRole('link',{name:/任务已暂停.*返回工作台/})).toBeInViewport()
})
