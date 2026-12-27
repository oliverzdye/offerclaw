import { expect, test, type Cookie, type Page } from '@playwright/test'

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

// Reuse one temporary account per worker only when all mutations are mocked.
// Each test still gets its own browser context, routes and page.
let readOnlyCookies: Cookie[] | undefined
async function prepareReadOnly(page: Page) {
  if (readOnlyCookies) return page.context().addCookies(readOnlyCookies)
  await prepare(page)
  readOnlyCookies = await page.context().cookies()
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
  await expect(page).toHaveURL(/history\?date=2026-01-03&status=outcomes$/)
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

test('BS login checks distinguish blocked, verification and login states without rendering diagnostics', async ({page})=>{
  await prepareReadOnly(page)
  let status = ''
  await page.route('**/api/boss/check', route => route.fulfill({
    json:{success:status==='ready',status,message:'private diagnostic'},
  }))
  for (const width of [1440,390,320]) {
    await page.setViewportSize({width,height:width===320?568:844})
    await page.goto('/dashboard')
    await page.getByRole('combobox',{name:'选择渠道'}).click()
    await page.getByRole('option',{name:'BS',exact:true}).click()
    const check = page.getByRole('button',{name:'检查登录'})
    for (const [state,hint] of [
      ['blocked','BS 暂时限制访问'],['verification','BS 需要安全验证'],
      ['blank','BS 页面未能显示，暂时无法确认登录状态'],
      ['login_required','尚未登录 BS'],['unavailable','暂时无法确认 BS 登录状态'],
    ]) {
      status = state
      await check.click()
      await expect(page.getByRole('alert')).toContainText(hint)
      await expect(page.locator('body')).not.toContainText('private diagnostic')
    }
    status = 'ready'
    await check.click()
    await expect(page.getByText('登录状态正常',{exact:true})).toBeVisible()
    expect(await page.evaluate(()=>document.documentElement.scrollWidth)).toBe(width)
  }
})

test('BS standalone login checks the same tab and keeps it available until explicitly closed', async ({page})=>{
  await prepareReadOnly(page)
  const stats = await (await page.request.get('/api/stats')).json()
  let phase: string | null = null
  let open=false
  const actions: string[] = []
  await page.route('**/api/stats', r=>r.fulfill({json:{...stats,boss_check_phase:phase,boss_session_open:open}}))
  await page.route('**/api/task/*', r=>{
    if (r.request().method()!=='POST') return r.continue()
    actions.push(new URL(r.request().url()).pathname)
    return r.abort()
  })
  await page.route('**/api/boss/check', r=>{
    const {action} = r.request().postDataJSON()
    actions.push(action)
    phase = action==='manual' ? (page.viewportSize()?.width===320 ? 'blank' : 'login_required') : null
    open = !phase && action!=='close'
    return r.fulfill({json:{success:!phase,status:phase || (open?'ready':'closed'),waiting:!!phase}})
  })
  for (const width of [1440,390,320]) {
    actions.length=0
    await page.setViewportSize({width,height:width===320?568:844})
    await page.goto('/dashboard')
    await page.getByRole('combobox',{name:'选择渠道'}).click()
    await page.getByRole('option',{name:'BS',exact:true}).click()
    const manual = page.getByRole('button',{name:'手动登录'})
    const close = page.getByRole('button',{name:'关闭专用窗口'})
    const check = page.getByRole('button',{name:'检查登录'})
    const ready = page.getByText('专用 Chrome 已打开，BS 任务将沿用原标签页。')
    await expect(manual).toBeInViewport()
    await manual.click()
    const panel = page.locator('.launch')
    await expect(panel).toContainText('本次只检查登录，不会启动任务')
    await expect(panel).not.toContainText(/打开 BOSS 直聘|www\.zhipin\.com/)
    if (width===320) await expect(panel).toContainText('如果原标签页一直空白，可关闭专用窗口')
    await expect(panel).not.toContainText(/退出|开始新任务|自动继续/)
    await expect(close).toBeInViewport()
    await page.getByRole('button',{name:'确认登录'}).click()
    await expect(ready).toBeVisible()
    await expect(manual).toHaveCount(0)
    await expect(check).toBeVisible()
    await expect(page.getByRole('button',{name:'开始新任务'})).toBeVisible()
    expect(await page.evaluate(()=>document.documentElement.scrollWidth)).toBe(width)
    await page.reload()
    await expect(ready).toBeVisible()
    expect(actions).toEqual(['manual','confirm'])
    await check.click()
    await expect(page.getByText('登录状态正常',{exact:true})).toBeVisible()
    await close.click()
    await expect(ready).toHaveCount(0)
    expect(actions).toEqual(['manual','confirm','open','close'])
  }
})

test('BS auto-continues an initial login on the same tab and offers a non-closing manual check', async ({page})=>{
  await prepareReadOnly(page)
  const stats = await (await page.request.get('/api/stats')).json()
  const waiting = {...stats,current_platform:'boss',task_phase:'waiting_boss_login',
    task_running:true,waiting_for_login:true,boss_check_phase:null}
  let state=waiting
  const posts: unknown[]=[]
  const refresh = () => page.evaluate(()=>document.dispatchEvent(new Event('visibilitychange')))
  await page.route('**/api/stats', r=>r.fulfill({json:state}))
  await page.route('**/api/boss/check', r=>{
    posts.push(r.request().postDataJSON())
    return r.abort()
  })
  await page.route('**/api/task/*', r=>{
    if (r.request().method()!=='POST') return r.continue()
    posts.push([new URL(r.request().url()).pathname,r.request().postData(),r.request().headers()['x-bs-login-phase']])
    state = {...state,task_message:'仍未确认。private diagnostic'}
    return r.fulfill({json:{success:true}})
  })
  for (const width of [1440,390,320]) {
    posts.length=0
    state=waiting
    await page.setViewportSize({width,height:width===320?568:844})
    await page.goto('/dashboard')
    const panel = page.locator('.launch')
    const confirm = panel.getByRole('button',{name:'我已登录，继续',exact:true})
    const stop = panel.getByRole('button',{name:'停止任务',exact:true})
    await expect(panel.getByRole('heading',{name:'请在 BS 窗口中登录'})).toBeVisible()
    await expect(confirm).toBeInViewport()
    await expect(stop).toBeInViewport()
    await expect(panel).toContainText('同一标签页自动继续')
    await expect(panel).not.toContainText(/退出|关闭专用窗口|开始新任务|5 分钟/)
    expect(await page.evaluate(()=>document.documentElement.scrollWidth)).toBe(width)
    expect(posts).toEqual([])
    if (width===320) {
      state={...waiting,task_phase:'waiting_boss_login_blank'}
      await refresh()
      await expect(panel.getByRole('heading',{name:'BS 页面未能显示'})).toBeVisible()
      await expect(panel).toContainText('请等待原标签页显示 BS 页面')
      await expect(panel).toContainText('同一标签页自动继续')
      await expect(confirm).toBeInViewport()
    }
    if (width!==390) {
      await confirm.click()
      const title = width===320 ? 'BS 页面仍未显示' : '仍未确认 BS 登录状态'
      await expect(panel.getByRole('heading',{name:title})).toBeVisible()
      await expect(panel).not.toContainText('private diagnostic')
      await expect(confirm).toBeEnabled()
    }
    await page.reload()
    await expect(confirm).toBeEnabled()
    state={...waiting,task_phase:'searching',waiting_for_login:false}
    await refresh()
    await expect(panel.getByRole('heading',{name:'正在搜索'})).toBeVisible()
    await expect(confirm).toHaveCount(0)
    await expect(panel).not.toContainText('关闭专用窗口')
    state={...stats,current_platform:'boss',task_phase:'completed',boss_session_open:true}
    await refresh()
    await expect(panel.getByRole('button',{name:'关闭专用窗口'})).toBeVisible()
    expect(posts).toEqual(width===390 ? [] : [['/api/task/confirm-login',null,'initial']])
  }
})

test('BS handles legacy return state without reopening the site or acknowledging verification', async ({page})=>{
  await prepareReadOnly(page)
  const stats = await (await page.request.get('/api/stats')).json()
  const waiting = {...stats,current_platform:'boss',task_phase:'waiting_boss_return',
    task_running:true,waiting_for_login:true,task_message:'private diagnostic'}
  let state = waiting
  const posts: unknown[] = []
  await page.route('**/api/stats',r=>r.fulfill({json:state}))
  await page.route('**/api/**',r=>{
    const request = r.request()
    if (request.method()!=='POST') return r.fallback()
    const path = new URL(request.url()).pathname
    posts.push([path,request.postData(),request.headers()['x-bs-login-phase']])
    if (path !== '/api/task/confirm-login') return r.abort()
    state = {...waiting,task_message:'仍未确认。private diagnostic'}
    return r.fulfill({json:{success:true}})
  })
  const panel = page.locator('.launch')
  const confirm = panel.getByRole('button',{name:'我已登录，继续'})
  for (const width of [1440,390,320]) {
    state = waiting
    posts.length=0
    await page.setViewportSize({width,height:width===320?568:844})
    await page.goto('/dashboard')
    await expect(panel.getByRole('heading',{name:'专用 Chrome 已离开登录页'})).toBeInViewport()
    await expect(panel).toContainText('可以停止本轮任务')
    await expect(panel).not.toContainText(/private diagnostic|www\.zhipin\.com|打开 BOSS 直聘|关闭专用窗口|5 分钟/)
    await expect(panel.locator('a[href*="zhipin.com"]')).toHaveCount(0)
    await expect(confirm).toBeInViewport()
    await expect(panel.getByRole('button',{name:'停止任务'})).toBeInViewport()
    expect(await page.evaluate(()=>document.documentElement.scrollWidth)).toBe(width)
    expect(posts).toEqual([])
    await confirm.click()
    await expect(panel.getByRole('heading',{name:'仍未确认 BS 登录状态'})).toBeVisible()
    await expect(panel).not.toContainText(/private diagnostic|打开 BOSS 直聘/)
    state = {...waiting,task_phase:'waiting_verification'}
    await page.evaluate(()=>document.dispatchEvent(new Event('visibilitychange')))
    await expect(panel.getByRole('button',{name:'已完成验证'})).toBeInViewport()
    await expect(confirm).toHaveCount(0)
    await expect(panel).not.toContainText(/自动继续|打开 BOSS 直聘|5 分钟/)
    expect(posts).toEqual([['/api/task/confirm-login',null,'initial']])
  }
})

const aiPreset = {id:'ai',name:'AI产品经理',keywords:'AI产品\nAI产品经理',city_name:'北京'}

async function expectBsAutomation(page:Page) {
  const panel = page.locator('.launch')
  await expect(panel.getByRole('button',{name:'专用窗口',exact:true})).toHaveCount(0)
  await expect(panel.getByRole('textbox',{name:'粘贴职位'})).toHaveCount(0)
  await expect(panel).not.toContainText(/浏览器搜索|手动沟通|粘贴职位|下载 Chrome 扩展|导入 BS 职位/)
  await expect(panel.locator('a[href*="zhipin.com"]')).toHaveCount(0)
  expect(await page.evaluate(()=>document.documentElement.scrollWidth)).toBe(page.viewportSize()?.width)
}

test('BS starts a review-first search from the selected preset without a mode switch or import', async ({page})=>{
  await prepareReadOnly(page)
  const config = await (await page.request.get('/api/config')).json()
  config.search = {...config.search,platform:'liepin',boss_review_first:true,job_presets:[...presets,aiPreset]}
  config.apply = {...config.apply,dry_run:false,require_confirmation:false}
  await page.route('**/api/config',r=>r.fulfill({json:config}))
  const calls: string[] = []
  const starts: unknown[] = []
  await page.route('**/api/**', r=>{
    const path = new URL(r.request().url()).pathname
    if (r.request().method()!=='POST' && !path.startsWith('/api/boss/manual/')) return r.fallback()
    calls.push(path)
    if (path!=='/api/task/start') return r.abort()
    starts.push(r.request().postDataJSON())
    return r.fulfill({json:{success:true}})
  })
  const panel = page.locator('.launch')
  for (const width of [1440,390,320]) {
    calls.length=starts.length=0
    await page.setViewportSize({width,height:width===320?568:844})
    await page.goto('/dashboard')
    await panel.getByRole('combobox',{name:'选择渠道'}).click()
    await page.getByRole('option',{name:'BS',exact:true}).click()
    await panel.getByRole('combobox',{name:'本轮搜索方案'}).click()
    await page.getByRole('option',{name:'AI产品经理 · 北京'}).click()
    await expect(panel.getByRole('button',{name:'检查登录'})).toBeVisible()
    await expect(panel.getByRole('button',{name:'手动登录'})).toBeVisible()
    await expectBsAutomation(page)
    expect(calls).toEqual([])
    await panel.getByRole('button',{name:'开始新任务'}).click()
    await expect.poll(()=>starts.length).toBe(1)
    expect(calls).toEqual(['/api/task/start'])
    expect(starts[0]).toMatchObject({platform:'boss',job_preset_id:'ai',city:'北京',keywords:aiPreset.keywords,
      review_first:true,run_approved_only:false,dry_run:false})
  }
})

test('pending jobs show the time they entered the list on desktop and mobile', async ({page})=>{
  await prepareReadOnly(page)
  const jobs = [
    {id:1,job_title:'产品经理',company:'示例公司',score:80,applied_at:'2026-12-25 18:07:10',job_url:'https://www.zhipin.com/job_detail/1.html'},
    {id:2,job_title:'设计师',company:'示例团队',score:70,applied_at:'2026-12-27 09:05:33',job_url:'https://www.liepin.com/job/2.shtml'},
  ].map(job=>({...job,location:'北京',salary:'20-40K·15薪',status:'pending'}))
  await page.route('**/api/review/pending*', r=>r.fulfill({json:{
    records:new URL(r.request().url()).searchParams.get('scope')==='current'?jobs.slice(1):jobs,
  }}))
  const table=page.locator('.record-table')
  const first=table.locator('tbody tr').first()
  for (const width of [1440,1024,390,320]) {
    await page.setViewportSize({width,height:844})
    await page.goto('/review')
    await expect(table.locator('th')).toHaveText(['职位 / 公司','加入时间','薪资','匹配分','平台','操作'])
    const date=first.locator('.record-date')
    await expect(date).toBeVisible()
    await expect(date).toContainText('2026/12/25 18:07')
    if (width <= 390) await expect(date.locator('span')).toBeVisible()
    expect(await first.evaluate(el=>{
      const time=el.querySelector('.record-date')!.getBoundingClientRect()
      const actions=el.querySelector('.record-controls')!.getBoundingClientRect()
      return el.scrollWidth<=el.clientWidth && (time.right<=actions.left || time.bottom<=actions.top)
    })).toBe(true)
    await page.getByRole('combobox',{name:'排序方式'}).click()
    await page.getByRole('option',{name:'最新优先'}).click()
    await expect(date).toContainText('2026/12/27 09:05')
    await page.goto('/review?scope=current')
    await expect(table.locator('tbody tr')).toHaveCount(1)
    await expect(date).toContainText('2026/12/27 09:05')
  }
})

test('BS separates this search from older jobs and only submits the confirmed selection', async ({page})=>{
  await prepareReadOnly(page)
  const config = await (await page.request.get('/api/config')).json()
  config.search = {...config.search,platform:'boss',job_presets:[aiPreset],default_job_preset_id:'ai'}
  config.apply = {...config.apply,dry_run:false,require_confirmation:true}
  const base = await (await page.request.get('/api/stats')).json()
  const jobs = [1,2,3].map(id=>({
    id,job_title:'产品经理 '+id,company:'示例公司',location:'北京',salary:'50-80K',status:'pending',
    message:id===1 ? '您好，我对这个职位很感兴趣，欢迎查看我的附件简历。' : '您好，我想了解这个岗位。',
    job_url:'https://www.zhipin.com/job_detail/job'+id+'.html',
  }))
  const progress = {stage:'search',mode:'review',dry_run:false,keyword:'AI产品',page:2,max_pages:3,
    completed_pages:4,total_pages:6,saved_count:2,remaining:2}
  const done = {...base,current_platform:'boss',task_phase:'review_pending',pending_review_count:3,latest_pending_review_count:2}
  let state=done
  const posts:unknown[]=[]
  const refresh = () => page.evaluate(()=>document.dispatchEvent(new Event('visibilitychange')))
  await page.route('**/api/**', r=>{
    const req = r.request()
    const url = new URL(req.url())
    if (req.method()==='POST') {
      posts.push([url.pathname,req.postDataJSON()])
      return r.fulfill({json:{success:true,platform:'boss',auto_apply_started:true}})
    }
    if (url.pathname==='/api/config') return r.fulfill({json:config})
    if (url.pathname==='/api/stats') return r.fulfill({json:state})
    if (url.pathname==='/api/review/pending') return r.fulfill({
      json:{records:url.searchParams.get('scope')==='current'?jobs.slice(0,2):jobs},
    })
    return r.continue()
  })
  const panel=page.locator('.launch')
  for (const width of [1440,390,320]) {
    posts.length=0
    await page.setViewportSize({width,height:width===320?568:844})
    state={...done,task_running:true,task_phase:'searching',task_progress:progress}
    await page.goto('/dashboard')
    await expect(panel).toContainText('符合条件的岗位会自动加入待确认')
    await expect(panel).toContainText('本轮已加入待确认 2 个岗位')
    state={...done,latest_pending_review_count:0}
    await refresh()
    await expect(panel).toContainText('本轮暂无待确认岗位')
    await expect(panel.getByRole('link',{name:'查看待确认'})).toHaveAttribute('href','/review')
    state=done
    await refresh()
    await expect(panel).toContainText('本轮有 2 个岗位待确认')
    await panel.getByRole('link',{name:'查看本轮待确认'}).click()
    await expect(page).toHaveURL(/review\?scope=current$/)
    const rows=page.locator('.record-table tbody tr')
    await expect(rows).toHaveCount(2)
    const detail=page.getByRole('dialog',{name:'投递详情'})
    await rows.nth(0).locator('.record-job').click()
    await expect(detail).toContainText('备用招呼语')
    await expect(detail).toContainText('您好，我对这个职位很感兴趣。')
    await expect(detail).toContainText('优先发送 BS「常用语」第一条')
    await expect(detail).not.toContainText('附件简历')
    await page.keyboard.press('Escape')
    await rows.nth(1).locator('.record-job').click()
    await expect(detail).toContainText('自定义招呼语')
    await expect(detail).toContainText(jobs[1].message)
    await expect(detail).not.toContainText('备用招呼语')
    await page.keyboard.press('Escape')
    await page.getByRole('button',{name:'全部待确认'}).click()
    await expect(rows).toHaveCount(3)
    await page.getByRole('checkbox',{name:'选择 产品经理 3'}).check()
    await page.getByRole('button',{name:'本轮待确认'}).click()
    await expect(rows).toHaveCount(2)
    await expect(page.getByRole('button',{name:'通过并投递'})).toHaveCount(0)
    await page.getByRole('checkbox',{name:'选择本页'}).check()
    const send=page.getByRole('button',{name:'通过并投递'})
    await expect(send).toBeInViewport()
    await send.click()
    const dialog=page.getByRole('dialog',{name:'确认投递 2 个岗位？'})
    await expect(dialog).toContainText('在专用 Chrome 中打开职位详情')
    await expect(dialog).toContainText('点击「立即沟通」并自动发送招呼语')
    await expect(dialog).toContainText('有自定义模板时，按已确认的内容发送')
    await expect(dialog).toContainText('优先发送 BS「常用语」第一条')
    await expect(dialog).toContainText('弹窗无常用语时使用备用模板')
    await expect(dialog).toContainText('确认招呼语已发出后计为投递成功，不发送简历')
    await expect(dialog).toContainText('已确认待投递')
    await dialog.getByRole('button',{name:'取消'}).click()
    expect(posts).toEqual([])
    await send.click()
    await dialog.getByRole('button',{name:'确认投递'}).click()
    await expect(page.locator('.record-notice')).toContainText('2 个 BS 岗位已加入投递队列')
    await expect(page.getByRole('link',{name:'查看进度'})).toBeVisible()
    expect(posts).toEqual([['/api/review/decision',{record_ids:[1,2],decision:'approved',dry_run:false}]])
    expect(await page.evaluate(()=>document.documentElement.scrollWidth)).toBe(width)
  }
})

test('BS opens the approved job and keeps delivery results visible alongside pending jobs', async ({page})=>{
  await prepareReadOnly(page)
  const base = await (await page.request.get('/api/stats')).json()
  const counts = {success:0,dry_run:0,failed:0,skipped:0,unconfirmed:0}
  const done = {...base,current_platform:'boss',task_phase:'review_pending',pending_review_count:4,latest_pending_review_count:2}
  const running = {...done,task_running:true,task_phase:'authenticating',task_progress:{
    stage:'delivery',mode:'approved',dry_run:false,keyword:'',page:0,max_pages:1,completed_pages:0,
    total_pages:0,saved_count:1,remaining:1,
  }}
  const outcomes = [
    ['failed','失败 1 个','查看失败原因','未找到可用的沟通按钮，本次未发送。请在 BS 职位页确认可以沟通后重试。'],
    ['failed','失败 1 个','查看失败原因','无法确定哪个沟通按钮对应所选岗位，本次未发送。请在 BS 职位页核对后重试。'],
    ['skipped','已跳过 1 个','查看跳过原因','已与招聘方沟通过，本次未重复发送。请在 BS 查看聊天记录。'],
    ['skipped','已跳过 1 个','查看跳过原因','该职位当前无法沟通，本次未发送。请在 BS 查看招聘状态。'],
    ['unconfirmed','待核实 1 个','核实投递记录','请在 BS 聊天中核实招呼语是否已发出，系统不会重复发送。'],
    ['success','投递成功 1 个（招呼语已发出）','查看成功记录',''],
  ]
  const row = {id:44,job_title:'产品经理',company:'示例公司',applied_at:'2026-01-02 12:00:00',
    job_url:'https://www.zhipin.com/job_detail/job44.html', message:'您好，想和您聊聊产品经理岗位。'}
  let state = running
  let record: typeof row & { status?:string; failure_hint?:string } = row
  const requests: string[] = []
  await page.route('**/api/**',route=>{
    const req=route.request()
    if (req.method()==='POST') {
      requests.push(req.url())
      return route.abort()
    }
    const path=new URL(req.url()).pathname
    if (path==='/api/stats') return route.fulfill({json:state})
    if (path==='/api/records') return route.fulfill({json:{records:[record],total:1,total_pages:1}})
    return route.continue()
  })
  const refresh = () => page.evaluate(()=>document.dispatchEvent(new Event('visibilitychange')))
  const panel = page.locator('.launch')
  for (const width of [1440,390,320]) {
    await page.setViewportSize({width,height:width===320?568:844})
    state=running
    await page.goto('/dashboard')
    await expect(panel).toContainText('正在打开所选职位详情并检查 BS 登录状态')
    state={...running,task_phase:'applying_approved'}
    await refresh()
    await expect(panel).toContainText('已沟通的岗位会自动跳过')
    await expect(panel).toContainText('发送模板招呼语')
    await expect(panel).toContainText('还有 1 个岗位待处理')
    for (const [status,summary,action,failure_hint] of outcomes) {
      state={...done,last_delivery_counts:{...counts,[status]:1},task_message:'private diagnostic'}
      record={...row,status,failure_hint}
      await refresh()
      await expect(panel).toContainText(summary + '。另有 4 个岗位待确认。')
      await expect(page.locator('.phase-label')).toHaveText(status==='failed' ? '有岗位投递失败'
        : status==='unconfirmed' ? '有投递待核实' : '本轮投递已结束')
      await expect(panel).not.toContainText('private diagnostic')
      await expect(panel.getByRole('link',{name:'查看本轮待确认'})).toBeVisible()
      await panel.getByRole('link',{name:action}).click()
      await expect(page).toHaveURL('/history?platform=BS&status='+status)
      await page.getByRole('button',{name:'查看详情 产品经理'}).click()
      const detail=page.getByRole('dialog',{name:'投递详情'})
      if (failure_hint) await expect(detail).toContainText(failure_hint)
      if (status !== 'skipped') {
        await expect(detail).toContainText(status==='success' ? '已发送的招呼语' : status==='unconfirmed' ? '待核对的招呼语' : '自定义招呼语')
        await expect(detail).toContainText(row.message)
      }
      await expect(detail).not.toContainText('简历卡片')
      await expect(detail.getByRole('button',{name:'再次投递'})).toHaveCount(status==='failed'?1:0)
      await expect(detail.getByRole('button',{name:'标记已投递'})).toHaveCount(status==='unconfirmed'?1:0)
      expect(await detail.evaluate(el=>el.scrollWidth-el.clientWidth)).toBe(0)
      expect(await page.evaluate(()=>document.documentElement.scrollWidth)).toBe(width)
      await page.goBack()
      await expect(detail).toHaveCount(0)
      await expect(page).toHaveURL('/history?platform=BS&status='+status)
      await page.goBack()
      await expect(page).toHaveURL('/dashboard')
    }
  }
  expect(requests).toEqual([])
})

test('BS restores a zero-page search beside pending and approved jobs and rechecks a blank login in place', async ({page})=>{
  await prepareReadOnly(page)
  const config = await (await page.request.get('/api/config')).json()
  config.search = {...config.search,platform:'boss',job_presets:[aiPreset,...presets],default_job_preset_id:'ai'}
  const base = await (await page.request.get('/api/stats')).json()
  const progress = {stage:'search',mode:'review',dry_run:false,keyword:'AI产品',city:'北京',page:1,
    max_pages:3,completed_pages:0,total_pages:6,saved_count:0,remaining:0,resume_key:'saved-bs-review'}
  const interrupted = {...base,current_platform:'boss',task_phase:'interrupted',task_running:false,waiting_for_login:false,
    pending_review_count:3,resumable_approved_count:2,interrupted_task_resumable:true,task_progress:progress}
  const waiting = {...interrupted,task_phase:'waiting_boss_login_blank',task_running:true,waiting_for_login:true,
    interrupted_task_resumable:false}
  let state=interrupted
  const calls: unknown[] = []
  await page.route('**/api/config',r=>r.fulfill({json:config}))
  await page.route('**/api/stats',r=>r.fulfill({json:state}))
  await page.route('**/api/**',r=>{
    const request = r.request()
    const path = new URL(request.url()).pathname
    if (request.method()!=='POST' && !path.startsWith('/api/boss/manual/')) return r.fallback()
    calls.push([path,request.postData() ? request.postDataJSON() : null])
    if (path==='/api/task/restart-last') state=waiting
    else if (path==='/api/task/confirm-login') state={...waiting,task_phase:'searching',waiting_for_login:false}
    else return r.abort()
    return r.fulfill({json:{success:true}})
  })
  const panel=page.locator('.launch')
  const resume=panel.getByRole('button',{name:'恢复中断任务'})
  for (const width of [1440,390,320]) {
    calls.length=0
    state=interrupted
    await page.setViewportSize({width,height:width===320?568:844})
    await page.goto('/dashboard')
    await expect(resume).toBeInViewport()
    await page.reload()
    await expect(resume).toBeInViewport()
    await expect(panel.getByRole('combobox',{name:'本轮搜索方案'})).toContainText('AI产品经理 · 北京')
    await expect(panel.getByRole('link',{name:'查看待确认'})).toBeVisible()
    await expect(panel.getByRole('link',{name:'查看已确认待投递'})).toBeVisible()
    await expect(panel.getByRole('status',{name:'BS 任务进度'})).toContainText('已完成 0 / 6 页')
    await expectBsAutomation(page)
    await resume.click()
    const dialog=page.getByRole('dialog')
    await expect(dialog).toContainText('从「AI产品」第 1 页继续')
    await expect(dialog).toContainText('不会自动投递')
    expect(calls).toEqual([])
    await dialog.getByRole('button',{name:'确认恢复'}).click()
    await expect(panel.getByRole('heading',{name:'BS 页面未能显示'})).toBeVisible()
    await expectBsAutomation(page)
    await panel.getByRole('button',{name:'我已登录，继续'}).click()
    await expect(panel.getByRole('heading',{name:'正在搜索'})).toBeVisible()
    expect(calls).toEqual([['/api/task/restart-last',{resume_key:progress.resume_key}],['/api/task/confirm-login',null]])
  }
})

test('BS login loss requires an explicit check in the dedicated tab before restoring a checkpoint', async ({page})=>{
  await prepareReadOnly(page)
  const base = await (await page.request.get('/api/stats')).json()
  const interrupted = {...base,current_platform:'boss',task_phase:'interrupted',boss_session_open:true,
    boss_login_page_lost:true,task_message:'请先登录 BS。',task_running:false,waiting_for_login:false,
    interrupted_task_resumable:true,pending_review_count:116,resumable_approved_count:1,task_progress:{
      stage:'search',mode:'review',dry_run:false,keyword:'AI产品',city:'北京',page:1,
      max_pages:3,completed_pages:0,total_pages:6,saved_count:0,remaining:0,resume_key:'login-interrupted',
    }}
  let state = interrupted
  const posts: unknown[] = []
  await page.route('**/api/stats',r=>r.fulfill({json:state}))
  await page.route('**/api/**',r=>{
    const request=r.request()
    if (request.method()!=='POST') return r.fallback()
    const path=new URL(request.url()).pathname
    const body=request.postDataJSON()
    posts.push([path,body])
    if (path==='/api/boss/check') {
      if (body.action==='open' || body.action==='manual') {
        const status=body.action==='open' ? 'blank' : 'login_required'
        state={...state,boss_check_phase:status}
        return r.fulfill({json:{success:false,status,waiting:true}})
      }
      if (body.action==='close') {
        state={...state,boss_session_open:false,boss_login_page_lost:state.interrupted_task_resumable,boss_check_phase:null}
        return r.fulfill({json:{success:true,status:'closed'}})
      }
      if (body.action!=='confirm') return r.abort()
      state={...state,boss_login_page_lost:false,boss_check_phase:null,task_message:'请核对投递记录后再恢复任务。'}
      return r.fulfill({json:{success:true,status:'ready'}})
    }
    if (path==='/api/task/stop') {
      state={...state,task_phase:'stopped',interrupted_task_resumable:false,task_progress:null}
      return r.fulfill({json:{success:true}})
    }
    if (path!=='/api/task/restart-last') return r.abort()
    state={...state,task_phase:'authenticating',task_running:true,interrupted_task_resumable:false}
    return r.fulfill({json:{success:true}})
  })
  const panel=page.locator('.launch')
  const button=(name:string)=>panel.getByRole('button',{name,exact:true})
  const manual=button('打开 BS 登录页')
  const resume=button('恢复中断任务')
  const stop=button('停止任务')
  const start=button('开始新任务')
  const dialog=page.getByRole('dialog')
  for(const width of [1440,390,320]){
    state=interrupted
    posts.length=0
    await page.setViewportSize({width,height:width===320?568:844})
    await page.goto('/dashboard')
    await expect(panel.getByRole('heading',{name:'请重新打开 BS 登录页'})).toBeInViewport()
    await expectBsAutomation(page)
    await expect(panel).not.toContainText(/在浏览器检查登录|自动继续/)
    await expect(panel.getByRole('status',{name:'BS 任务进度'})).toContainText('已完成 0 / 6 页')
    await expect(manual).toBeInViewport()
    await expect(stop).toBeInViewport()
    await expect(resume).toHaveCount(0)
    await expect(start).toBeDisabled()
    await page.reload()
    await expect(manual).toBeVisible()
    expect(posts).toEqual([])
    await button('检查登录').click()
    await expect(panel.getByRole('heading',{name:'专用 Chrome 未显示 BS 页面'})).toBeVisible()
    await expect(panel).toContainText('若页面一直退出，请先暂停尝试')
    await expect(start).toHaveCount(0)
    await expect(stop).toBeInViewport()
    await expect(manual).toBeInViewport()
    await expect(resume).toHaveCount(0)
    await manual.click()
    await expect(button('确认登录')).toBeInViewport()
    await expect(manual).toHaveCount(0)
    await expect(stop).toBeInViewport()
    await expect(resume).toHaveCount(0)
    state={...state,boss_check_phase:'verification'}
    await page.reload()
    await expect(button('已完成验证')).toBeInViewport()
    await expect(stop).toBeInViewport()
    await expect(manual).toHaveCount(0)
    await expect(button('检查登录')).toHaveCount(0)
    await expect(resume).toHaveCount(0)
    state={...state,boss_check_phase:'login_required'}
    await page.reload()
    await button('确认登录').click()
    await expect(resume).toBeInViewport()
    await expect(start).toBeEnabled()
    expect(posts).toEqual(['open','manual','confirm'].map(action=>['/api/boss/check',{action}]))
    await resume.click()
    await dialog.getByRole('button',{name:'确认恢复'}).click()
    await expect(panel.getByRole('heading',{name:'正在检查登录状态'})).toBeVisible()
    await expect(page.getByText('已恢复上次任务')).toHaveCount(0)
    expect(posts[3]).toEqual(['/api/task/restart-last',{resume_key:'login-interrupted'}])

    state=interrupted
    posts.length=0
    await page.reload()
    await manual.click()
    await expect(button('确认登录')).toBeVisible()
    await stop.click()
    await expect(dialog).toContainText('清除本轮进度')
    await dialog.getByRole('button',{name:'停止任务'}).click()
    await expect(stop).toHaveCount(0)
    expect(posts).toEqual([['/api/boss/check',{action:'manual'}],['/api/task/stop',{resume_key:'login-interrupted'}]])
    state={...state,boss_check_phase:null}
    await page.reload()
    await expect(manual).toBeInViewport()
    await expect(start).toBeDisabled()
    await expect(resume).toHaveCount(0)
    await expect(stop).toHaveCount(0)
    await panel.getByRole('combobox',{name:'选择渠道'}).click()
    await page.getByRole('option',{name:'LP',exact:true}).click()
    await expect(start).toBeEnabled()
    await expect(manual).toHaveCount(0)
    await button('关闭专用窗口').click()
    await expect(button('关闭专用窗口')).toHaveCount(0)
    expect(posts[2]).toEqual(['/api/boss/check',{action:'close'}])
  }
})

test('BS repeated return keeps controls and opens only an optional standalone listing',async ({page})=>{
  await prepareReadOnly(page)
  const base = await (await page.request.get('/api/stats')).json()
  const progress={stage:'search',mode:'review',dry_run:false,city:'北京',keyword:'AI产品 & C++',page:2,
    max_pages:3,completed_pages:1,total_pages:6,saved_count:2,remaining:0,resume_key:'not-for-the-link'}
  const returned={...base,current_platform:'boss',task_phase:'interrupted',boss_check_phase:'blank',
    boss_login_page_lost:true,boss_entry_returned:true,boss_session_open:true,task_progress:progress,
    task_running:false,waiting_for_login:false,interrupted_task_resumable:true}
  let state=returned
  const posts:unknown[]=[]
  const visits:string[]=[]
  await page.context().route('https://www.zhipin.com/**', r=>{
    visits.push(r.request().url())
    return r.fulfill({status:200,contentType:'text/html',body:'<title>Local fixture</title>'})
  })
  await page.route('**/api/stats', r=>r.fulfill({json:state}))
  await page.route('**/api/**', r=>{
    const req=r.request()
    if(req.method()!=='POST') return r.fallback()
    posts.push([new URL(req.url()).pathname,req.postDataJSON()])
    state={...returned,boss_login_page_lost:false,boss_entry_returned:false,boss_check_phase:null}
    return r.fulfill({json:{status:'ready',success:true}})
  })
  const panel=page.locator('.launch')
  const listing=panel.getByRole('link',{name:'在官网查看职位'})
  const again=panel.getByRole('heading',{name:'BS 页面再次退回'})
  for(const width of [1440,390,320]){
    state=returned
    posts.length=0
    visits.length=0
    await page.setViewportSize({width,height:width===320?568:844})
    await page.goto('/dashboard')
    await expect(again).toBeInViewport()
    await expect(panel.getByRole('button',{name:/打开 BS 登录页|恢复中断任务|开始新任务/})).toHaveCount(0)
    for (const name of ['检查登录','停止任务','关闭专用窗口']) {
      await expect(panel.getByRole('button',{name,exact:true})).toBeInViewport()
    }
    await expect(panel.getByRole('status',{name:'BS 任务进度'})).toContainText('已完成 1 / 6 页')
    await expect(panel).toContainText('登录状态不会同步')
    await expect(listing).toHaveAttribute('target','_blank')
    await expect(listing).toHaveAttribute('rel','noopener noreferrer')
    await expect(listing).toHaveAttribute('href','https://www.zhipin.com/web/geek/jobs?query=AI%E4%BA%A7%E5%93%81+%26+C%2B%2B&city=101010100&page=2')
    expect(await page.evaluate(()=>document.documentElement.scrollWidth)).toBe(width)
    expect(visits).toEqual([])
    const opened=page.waitForEvent('popup')
    await listing.click()
    const tab=await opened
    await expect(tab).toHaveTitle('Local fixture')
    expect(await tab.evaluate(()=>window.opener===null && !document.referrer)).toBe(true)
    await tab.close()
    expect(visits).toHaveLength(1)
    expect(posts).toEqual([])
    await panel.getByRole('button',{name:'检查登录'}).click()
    await expect(panel.getByRole('button',{name:'恢复中断任务'})).toBeVisible()
    await expect(listing).toHaveCount(0)
    await expect(page.getByText(/已确认 BS 登录成功/)).toBeVisible()
    state=returned
    await page.evaluate(()=>document.dispatchEvent(new Event('visibilitychange')))
    await expect(again).toBeVisible()
    await expect(page.getByText(/已确认 BS 登录成功/)).toHaveCount(0)
    expect(posts).toEqual([['/api/boss/check',{action:'confirm'}]])
  }
  const refresh=async (changes:object)=>{
    state={...returned,...changes}
    await page.reload()
    await expect(panel.getByRole('heading')).toBeVisible()
  }
  for(const excluded of [
    {task_progress:{...progress,stage:'delivery'}},{task_progress:{...progress,city:'未知城市'}},
    {task_progress:{...progress,page:0}},{task_progress:{...progress,keyword:''}},
    {task_progress:null},{boss_check_phase:'verification'},{task_message:'BS 已限制访问'},
    {boss_entry_returned:false},{task_running:true},{current_platform:'liepin'},
  ]){
    await refresh(excluded)
    await expect(listing).toHaveCount(0)
  }
  await refresh({task_progress:null,task_phase:'stopped',interrupted_task_resumable:false})
  await expect(listing).toHaveAttribute('href','https://www.zhipin.com/web/geek/jobs?query=%E4%BA%A7%E5%93%81%E8%AE%BE%E8%AE%A1&city=101020100&page=1')
  await expect(panel.getByRole('button',{name:'停止任务'})).toHaveCount(0)
  expect(posts).toEqual([['/api/boss/check',{action:'confirm'}]])
})

test('BS lost login blocks submission and retry with a link back to the workbench',async ({page})=>{
  await prepareReadOnly(page)
  const row={id:71,job_title:'产品经理',company:'示例公司',status:'pending',job_url:'https://www.zhipin.com/job_detail/test.html'}
  const posts:string[]=[]
  await page.route('**/api/review/pending*',r=>r.fulfill({json:{records:[row],total:1}}))
  await page.route('**/api/records?*',r=>r.fulfill({json:{records:[{...row,status:'failed'}],total:1,total_pages:1}}))
  await page.route('**/api/**',r=>{
    if (r.request().method()!=='POST') return r.fallback()
    posts.push(new URL(r.request().url()).pathname)
    return r.fulfill({status:409,json:{detail:'请先在专用 Chrome 完成 BS 登录并确认，再继续任务。'}})
  })
  const dialog=page.getByRole('dialog')
  const alert=page.getByRole('alert')
  for (const target of ['/review','/history?status=failed']) {
    await page.goto(target)
    if (target==='/review') await page.getByRole('button',{name:'投递',exact:true}).click()
    else {
      await page.getByRole('button',{name:'查看详情 产品经理'}).click()
      await dialog.getByRole('button',{name:'再次投递'}).click()
    }
    await dialog.getByRole('button',{name:/开始模拟|确认投递/}).click()
    await expect(alert).toContainText('尚未提交')
    await expect(alert.getByRole('link',{name:'前往工作台'})).toHaveAttribute('href','/dashboard')
  }
  expect(posts).toEqual(['/api/review/decision','/api/records/retry'])
})

test('a stop dialog stays bound to its original task across a live refresh', async ({page})=>{
  await prepareReadOnly(page)
  const base = await (await page.request.get('/api/stats')).json()
  let state = {...base, task_running:true, task_phase:'searching', task_key:'first'}
  const attempts: string[] = []
  await page.route('**/api/stats', r=>r.fulfill({json:state}))
  await page.route('**/api/task/stop', r=>{
    const key = r.request().headers()['x-mistfold-task']
    attempts.push(key)
    if (key !== state.task_key) {
      return r.fulfill({status:409, json:{detail:'任务已变化，请核对当前进度后再操作'}})
    }
    state = {...base, task_phase:'stopped', task_key:'idle'}
    return r.fulfill({json:{success:true}})
  })
  await page.goto('/dashboard')
  const panel = page.locator('.launch')
  const stop = panel.getByRole('button',{name:'停止任务',exact:true})
  const accept = page.getByRole('dialog').getByRole('button',{name:'停止任务'})
  await stop.click()
  state = {...state, task_key:'second', task_phase:'paused', task_paused:true}
  await page.evaluate(()=>document.dispatchEvent(new Event('visibilitychange')))
  await expect(panel.locator('h2')).toContainText('暂停')
  await accept.click()
  await expect(page.getByText(/本次操作未执行/)).toBeVisible()
  await expect(panel.getByRole('button',{name:'继续任务'})).toBeVisible()
  await stop.click()
  await accept.click()
  await expect(stop).toHaveCount(0)
  expect(attempts).toEqual(['first','second'])
})

test('BS can stop an interrupted task without resuming it or losing access to saved jobs', async ({page})=>{
  await prepareReadOnly(page)
  const config = await (await page.request.get('/api/config')).json()
  config.search = {...config.search,platform:'boss',job_presets:[aiPreset],default_job_preset_id:'ai'}
  const base = await (await page.request.get('/api/stats')).json()
  const progress = {stage:'search',mode:'review',dry_run:false,keyword:'AI产品',city:'北京',page:1,
    max_pages:3,completed_pages:0,total_pages:6,saved_count:0,remaining:0,resume_key:'interrupted-bs-search'}
  const interrupted = {...base,current_platform:'boss',task_phase:'interrupted',task_running:false,waiting_for_login:false,
    pending_review_count:116,resumable_approved_count:1,interrupted_task_resumable:true,task_progress:progress}
  let state = interrupted
  const posts: unknown[] = []
  await page.route('**/api/config',r=>r.fulfill({json:config}))
  await page.route('**/api/stats',r=>r.fulfill({json:state}))
  await page.route('**/api/**',r=>{
    const request = r.request()
    if (request.method() !== 'POST') return r.fallback()
    const path = new URL(request.url()).pathname
    posts.push([path,request.postData() ? request.postDataJSON() : null])
    if (path !== '/api/task/stop') return r.abort()
    state = {...interrupted,task_phase:'stopped',interrupted_task_resumable:false,task_progress:undefined}
    return r.fulfill({json:{success:true}})
  })
  const panel = page.locator('.launch')
  const resume = panel.getByRole('button',{name:'恢复中断任务'})
  const stop = panel.getByRole('button',{name:'停止任务',exact:true})
  const saved = panel.getByRole('status',{name:'BS 任务进度'})
  const dialog = page.getByRole('dialog')
  async function expectStopped() {
    await expect(panel.getByRole('link',{name:'查看待确认'})).toBeVisible()
    await expect(panel.getByRole('link',{name:'查看已确认待投递'})).toBeVisible()
    await expect(resume).toHaveCount(0)
    await expect(stop).toHaveCount(0)
    await expect(saved).toHaveCount(0)
  }
  for (const width of [1440,390,320]) {
    posts.length=0
    state=interrupted
    await page.setViewportSize({width,height:width===320?568:844})
    await page.goto('/dashboard')
    await expect(resume).toBeInViewport()
    await expect(stop).toBeInViewport()
    await expectBsAutomation(page)
    await stop.click()
    await expect(dialog).toContainText('进度')
    await expect(dialog).toContainText(/清除|放弃|无法恢复|不能恢复|不可恢复|无法继续/)
    await expect(dialog).toContainText('保留')
    await expect(dialog).toContainText('记录')
    await dialog.getByRole('button',{name:'取消'}).click()
    await expect(saved).toContainText('已完成 0 / 6 页')
    await expect(resume).toBeEnabled()
    expect(posts).toEqual([])
    await stop.click()
    await dialog.getByRole('button',{name:/停止/}).click()
    await expectStopped()
    await page.reload()
    await expectStopped()
    expect(posts).toEqual([['/api/task/stop',{resume_key:progress.resume_key}]])
  }
})

test('BS never replays a login check after a lost connection and stopping keeps the Chrome window', async ({page})=>{
  await prepareReadOnly(page)
  const base=await (await page.request.get('/api/stats')).json()
  const waiting={...base,current_platform:'boss',task_phase:'waiting_boss_login',
    task_running:true,waiting_for_login:true}
  const posts: unknown[]=[]
  let state=waiting
  let offline=false
  await page.route('**/api/stats', r=>offline?r.fulfill({status:503}):r.fulfill({json:state}))
  await page.route('**/api/task/*', r=>{
    if (r.request().method()!=='POST') return r.continue()
    const action = new URL(r.request().url()).pathname
    posts.push([action,r.request().postData()])
    if (action==='/api/task/stop') {
      state={...base,current_platform:'boss',task_phase:'stopped',boss_session_open:true}
      return r.fulfill({json:{success:true}})
    }
    offline=true
    return r.abort()
  })
  const refresh=()=>page.evaluate(()=>document.dispatchEvent(new Event('visibilitychange')))
  await page.goto('/dashboard')
  const confirm=page.getByRole('button',{name:'我已登录，继续',exact:true})
  await expect(confirm).toBeEnabled()
  expect(posts).toEqual([])
  await confirm.click()
  await expect(page.getByText(/暂时无法确认操作结果/)).toBeVisible()
  await expect(confirm).toBeDisabled()
  expect(posts).toEqual([['/api/task/confirm-login',null]])
  state={...waiting,task_phase:'waiting_boss_login_blank'}
  offline=false
  await refresh()
  await expect(page.getByRole('heading',{name:'BS 页面未能显示'})).toBeVisible()
  await page.getByRole('button',{name:'停止任务'}).click()
  const dialog=page.getByRole('dialog')
  await expect(dialog).toContainText('专用 Chrome 窗口会保持打开')
  await dialog.getByRole('button',{name:'停止任务'}).click()
  await expect(page.getByRole('button',{name:'开始新任务'})).toBeVisible()
  await expect(page.getByRole('button',{name:'关闭专用窗口'})).toBeVisible()
  await refresh()
  expect(posts).toEqual([['/api/task/confirm-login',null],['/api/task/stop',null]])
})

test('BS standalone login remains available after reload and early confirmation without launching a task', async ({page})=>{
  await prepareReadOnly(page)
  const stats = await (await page.request.get('/api/stats')).json()
  let phase: string | null = null
  const requests: string[] = []
  await page.route('**/api/task/*', r=>{
    if (r.request().method() === 'POST') {requests.push('task'); return r.abort()}
    return r.continue()
  })
  await page.route('**/api/stats', r=>r.fulfill({json:{...stats,boss_check_phase:phase}}))
  await page.route('**/api/boss/check', r=>{
    const action = r.request().postDataJSON().action
    requests.push(action)
    phase = action === 'close' ? null : 'login_required'
    return r.fulfill({json:{success:!phase, status:phase || 'closed', waiting:!!phase}})
  })
  for (const width of [1440,390,320]) {
    requests.length=0
    await page.setViewportSize({width,height:width===320?568:844})
    await page.goto('/dashboard')
    await page.getByRole('combobox',{name:'选择渠道'}).click()
    await page.getByRole('option',{name:'BS',exact:true}).click()
    await page.getByRole('button',{name:'检查登录'}).click()
    await expect(page.getByRole('heading',{name:'请在 BS 窗口中登录'})).toBeVisible()
    await page.reload()
    await expect(page.getByRole('button',{name:'开始新任务'})).toHaveCount(0)
    await page.getByRole('button',{name:'确认登录'}).click()
    await expect(page.getByRole('alert')).toContainText('尚未登录 BS')
    await expect(page.getByRole('button',{name:'关闭专用窗口'})).toBeInViewport()
    await page.getByRole('button',{name:'关闭专用窗口'}).click()
    await expect(page.getByRole('button',{name:'开始新任务'})).toBeVisible()
    expect(requests).toEqual(['open','confirm','close'])
    expect(await page.evaluate(()=>document.documentElement.scrollWidth)).toBe(width)
  }
})

test('BS progress survives reload and recovery only follows explicit confirmation of the saved task', async ({page})=>{
  await prepareReadOnly(page)
  const stats = await (await page.request.get('/api/stats')).json()
  const progress = {stage:'search',mode:'review',dry_run:false,keyword:'AI 产品',page:3,max_pages:5,
    completed_pages:7,total_pages:10,saved_count:14,remaining:0,resume_key:'private-key'}
  const interrupted = {...stats,current_platform:'boss',task_phase:'interrupted',task_message:'搜索已中断，已保留原有岗位。',
    interrupted_task_resumable:true,task_progress:progress}
  const running = {...interrupted,task_running:true,task_phase:'searching',interrupted_task_resumable:false}
  let state = interrupted
  const posts: unknown[] = []
  await page.route('**/api/stats', r=>r.fulfill({json:state}))
  await page.route('**/api/task/*', r=>{
    if (r.request().method()!=='POST') return r.continue()
    posts.push([new URL(r.request().url()).pathname, r.request().postDataJSON()])
    if (state.task_progress.resume_key !== progress.resume_key) return r.fulfill({status:409,json:{detail:'private'}})
    state=running
    return r.fulfill({json:{success:true}})
  })
  const panel = page.locator('.launch')
  const saved = panel.getByRole('status',{name:'BS 任务进度'})
  const resume = panel.getByRole('button',{name:'恢复中断任务'})
  const dialog = page.getByRole('dialog')
  const refresh = () => page.evaluate(()=>document.dispatchEvent(new Event('visibilitychange')))
  for (const width of [1440,390,320]) {
    posts.length=0
    await page.setViewportSize({width,height:width===320?568:844})
    state = interrupted
    await page.goto('/dashboard')
    await expect(saved).toContainText('已完成 7 / 10 页，已保存 14 个岗位')
    await page.reload()
    await expect(saved).toContainText('从「AI 产品」第 3 页继续')
    await expect(saved).toBeInViewport()
    await expect(resume).toBeInViewport()
    await expect(panel).not.toContainText('private-key')
    await panel.getByRole('button',{name:'开始新任务'}).click()
    await expect(dialog).toContainText('已保存的岗位仍会保留')
    await dialog.getByRole('button',{name:'取消'}).click()
    await resume.click()
    await expect(dialog).toContainText('从「AI 产品」第 3 页继续')
    await expect(dialog).toContainText('不会自动投递')
    await expect(dialog).not.toContainText('真实投递')
    await dialog.getByRole('button',{name:'取消'}).click()
    expect(posts).toEqual([])
    await resume.click()
    await dialog.getByRole('button',{name:'确认恢复'}).click()
    await expect(panel.getByRole('heading',{name:'正在搜索'})).toBeVisible()
    await expect(saved).toContainText('「AI 产品」第 3 页')
    await expect(saved).not.toContainText('继续')
    await panel.getByRole('button',{name:'停止任务'}).click()
    await expect(dialog).toContainText('停止后无法从当前位置恢复')
    await dialog.getByRole('button',{name:'取消'}).click()
    expect(posts).toEqual([['/api/task/restart-last',{resume_key:'private-key'}]])
    state={...running,task_phase:'waiting_verification',waiting_for_login:true}
    await refresh()
    await expect(panel.getByRole('button',{name:'已完成验证'})).toBeInViewport()
    await expect(saved).toHaveCount(0)
    expect(await page.evaluate(()=>document.documentElement.scrollWidth)).toBe(width)
  }
  posts.length=0
  state = interrupted
  await refresh()
  await resume.click()
  state={...interrupted,task_progress:{...progress,resume_key:'other-task',stage:'delivery',mode:'approved',remaining:4}}
  await refresh()
  await expect(saved).toContainText('还有 4 个岗位待处理')
  await dialog.getByRole('button',{name:'确认恢复'}).click()
  await expect(page.getByRole('alert')).toContainText('任务或方案已有变化')
  await expect(page.getByRole('alert')).not.toContainText('private')
  expect(posts).toEqual([['/api/task/restart-last',{resume_key:'private-key'}]])
  const row={id:71,job_title:'产品经理',company:'示例公司',status:'pending',job_url:'https://www.zhipin.com/job_detail/test.html'}
  await page.route('**/api/review/pending*',r=>r.fulfill({json:{records:[row],total:1}}))
  await page.route('**/api/review/decision',r=>{posts.push('unexpected approval');return r.abort()})
  await page.goto('/review')
  await page.getByRole('button',{name:'投递',exact:true}).click()
  await expect(dialog).toContainText('会替换上次 BS 任务的进度')
  await dialog.getByRole('button',{name:'取消'}).click()
  expect(posts).toHaveLength(1)
})

test('BS delivery recovery shows the remaining jobs and uses the saved delivery mode', async ({page})=>{
  await prepareReadOnly(page)
  const stats=await (await page.request.get('/api/stats')).json()
  const delivery={stage:'delivery',dry_run:false,mode:'approved',remaining:3,keyword:'',page:0,max_pages:0,
    total_pages:0,completed_pages:0,saved_count:6,resume_key:'do-not-display'}
  const posts:string[]=[]
  let progress=delivery
  await page.route('**/api/stats',r=>r.fulfill({json:{...stats,current_platform:'boss',task_phase:'interrupted',
    task_message:'本轮已中断，请先核对投递记录。',interrupted_task_resumable:true,task_progress:progress}}))
  await page.route('**/api/task/*',r=>{
    if (r.request().method()!=='POST') return r.continue()
    posts.push(r.request().url())
    return r.abort()
  })
  for (const width of [1440,390,320]) {
    await page.setViewportSize({width,height:width===320?568:844})
    for (const dry_run of [false,true]) {
      progress={...delivery,dry_run,mode:dry_run?'direct':'approved'}
      await page.goto('/dashboard')
      const saved=page.getByRole('status',{name:'BS 任务进度'})
      await expect(saved).toContainText('还有 3 个岗位待处理')
      await expect(saved).not.toContainText('第 0 页')
      await page.getByRole('button',{name:'恢复中断任务'}).click()
      const dialog=page.getByRole('dialog')
      await expect(dialog).toContainText('还有 3 个岗位待处理')
      await expect(dialog).toContainText(dry_run?'不会发送消息或简历':'真实投递')
      if (!dry_run) await expect(dialog).toContainText('发送模板招呼语，不发送简历')
      await expect(dialog).not.toContainText(dry_run?'真实投递':'仅模拟')
      await expect(dialog).not.toContainText('do-not-display')
      await expect(dialog.getByRole('button',{name:'确认恢复'})).toBeInViewport()
      await dialog.getByRole('button',{name:'取消'}).click()
      expect(await page.evaluate(()=>document.documentElement.scrollWidth)).toBe(width)
      expect(posts).toEqual([])
    }
  }
})

test('BS blank pages and login prompts only inspect the current window and require manual recovery', async ({page})=>{
  await prepareReadOnly(page)
  const base={...await (await page.request.get('/api/stats')).json(),current_platform:'boss'}
  const waiting={...base,task_running:true,waiting_for_login:true,boss_check_phase:null}
  const checking={...base,task_running:true,task_phase:'authenticating',task_message:'正在重新检查 BS 状态'}
  const clear='已确认 BS 登录，请手动恢复剩余任务。'
  let state=waiting
  const posts:unknown[]=[]
  const check=['/api/task/confirm-login',null]
  const refresh=()=>page.evaluate(()=>document.dispatchEvent(new Event('visibilitychange')))
  await page.route('**/api/stats',r=>r.fulfill({json:state}))
  await page.route('**/api/task/*',r=>{
    if (r.request().method()!=='POST') return r.continue()
    const path=new URL(r.request().url()).pathname
    expect(r.request().headers()['x-bs-login-phase']).toBeUndefined()
    posts.push([path,r.request().postData()])
    state=path==='/api/task/stop' ? {...base,task_phase:'stopped'} : checking
    return r.fulfill({json:{success:true}})
  })
  for (const width of [1440,390,320]) {
    await page.setViewportSize({width,height:width===320?568:844})
    for (const [task_phase,title,hint,again] of [
      ['waiting_boss_relogin','请在 BS 窗口确认登录','完成登录或安全验证','仍未确认 BS 登录状态'],
      ['waiting_boss_blank','BS 页面未能显示','请等待原标签页显示 BS 页面，再核对账号','BS 页面仍未显示'],
    ]) {
      posts.length=0
      state={...waiting,task_phase,task_message:'private diagnostic'}
      await page.goto('/dashboard')
      const panel=page.locator('.launch')
      const inspect=panel.getByRole('button',{name:'检查当前页面'})
      const stop=panel.getByRole('button',{name:'停止任务'})
      await expect(panel.getByRole('heading',{name:title})).toBeInViewport()
      await expect(panel).toContainText(hint)
      await expect(panel).toContainText('请在 5 分钟内检查当前页面')
      await expect(panel).toContainText('本轮结束后可手动恢复任务')
      await expect(panel).not.toContainText(/private diagnostic|登录失效|已登录，继续|恢复中断任务|开始新任务/)
      await expect(inspect).toBeInViewport()
      await expect(stop).toBeInViewport()
      expect(await page.evaluate(()=>document.documentElement.scrollWidth)).toBe(width)
      expect(posts).toEqual([])
      await inspect.click()
      await expect(panel.getByRole('heading',{name:'正在检查登录状态'})).toBeVisible()
      await expect(panel).toContainText('正在检查当前页面，请保持任务窗口打开')
      await expect(inspect).toHaveCount(0)
      state={...waiting,task_phase,task_message:'仍未完成。private diagnostic'}
      await refresh()
      await expect(panel.getByRole('heading',{name:again})).toBeInViewport()
      await expect(panel).not.toContainText('private diagnostic')
      await expect(inspect).toBeEnabled()
      expect(posts).toEqual([check])
      if (width===320 && task_phase==='waiting_boss_blank') {
        await stop.click()
        await page.getByRole('dialog').getByRole('button',{name:'停止任务'}).click()
        await expect(panel.getByRole('heading',{name:'任务已停止'})).toBeVisible()
        expect(posts).toEqual([check,['/api/task/stop',null]])
        continue
      }
      await inspect.click()
      await expect(panel.getByRole('heading',{name:'正在检查登录状态'})).toBeVisible()
      state={...base,task_phase:'interrupted',task_message:clear,interrupted_task_resumable:true}
      await refresh()
      await expect(panel).toContainText(clear)
      await panel.getByRole('button',{name:'恢复中断任务'}).click()
      const dialog=page.getByRole('dialog')
      await expect(dialog).toContainText('待核实的记录不会重复发送')
      await dialog.getByRole('button',{name:'取消'}).click()
      expect(posts).toEqual([check,check])
    }
  }
})

test('BS verification acknowledgement never restarts the task automatically', async ({page})=>{
  await prepareReadOnly(page)
  const stats = await (await page.request.get('/api/stats')).json()
  const posts:string[] = []
  const waiting = { ...stats, current_platform:'boss', task_phase:'waiting_verification',
    task_running:true, waiting_for_login:true, task_message:'请在浏览器中完成 BS 安全验证' }
  let state = waiting
  let resumable = true
  const clear = 'BS 安全验证已完成，请手动恢复剩余任务。'
  const blocked = 'BS 暂时限制访问，请在 BS 查看账号状态。'
  await page.route('**/api/stats',route=>route.fulfill({json:state}))
  await page.route('**/api/task/*',route=>{
    if (route.request().method() !== 'POST') return route.continue()
    const path = new URL(route.request().url()).pathname
    expect(route.request().headers()['x-bs-login-phase']).toBeUndefined()
    posts.push(path)
    state = posts.length===1 ? {...waiting,task_message:'仍未通过 BS 安全验证。'} :
      {...stats, current_platform:'boss',task_phase:'interrupted',task_message:resumable ? clear : blocked,
      interrupted_task_resumable:resumable}
    return route.fulfill({json:{success:true}})
  })
  for (const width of [1440,390,320]) {
    posts.length = 0
    state = waiting
    resumable = width !== 320
    await page.setViewportSize({width,height:width===320?568:844})
    await page.goto('/dashboard')
    await expect(page.getByRole('heading',{name:'请先完成 BS 安全验证'})).toBeVisible()
    const panel = page.locator('.launch')
    await expect(panel).toContainText('工作台会一直等待')
    await expect(panel).toContainText('请本人在原标签页完成验证')
    await expect(panel).toContainText('点击「已完成验证」复查')
    await expect(panel).toContainText('点击「恢复中断任务」')
    await expect(panel).not.toContainText(/5 分钟|自动继续/)
    await expect(panel.getByRole('button',{name:'恢复中断任务'})).toHaveCount(0)
    await expect(panel.getByRole('button',{name:'停止任务'})).toBeInViewport()
    expect(await page.evaluate(()=>document.documentElement.scrollWidth)).toBe(width)
    expect(posts).toEqual([])
    await expect(page.getByRole('button',{name:'已登录，继续'})).toHaveCount(0)
    const confirm = page.getByRole('button',{name:'已完成验证'})
    await expect(confirm).toBeInViewport()
    await confirm.click()
    await expect(page.getByRole('heading',{name:'仍未通过 BS 安全验证'})).toBeInViewport()
    await expect(confirm).toBeEnabled()
    expect(posts).toEqual(['/api/task/confirm-login'])
    await confirm.click()
    await expect(page.getByRole('heading',{name:'BS 任务已中断'})).toBeVisible()
    await expect(page.getByText(resumable ? clear : blocked,{exact:true})).toBeInViewport()
    const restart = page.getByRole('button',{name:'恢复中断任务'})
    if (resumable) {
      await restart.click()
      await page.getByRole('dialog').getByRole('button',{name:'取消'}).click()
    } else {
      await expect(restart).toHaveCount(0)
      await expect(page.getByRole('link',{name:'查看 BS 记录'})).toHaveAttribute('href','/history?platform=BS')
    }
    expect(posts).toEqual(['/api/task/confirm-login','/api/task/confirm-login'])
    expect(await page.evaluate(()=>document.documentElement.scrollWidth)).toBe(width)
  }
})

test('mobile preview confines navigation and dialogs to the phone viewport',async ({page})=>{
  await prepareReadOnly(page)
  await page.setViewportSize({width:1350,height:930})
  await page.goto('/mobile.html')
  await expect(page).toHaveTitle('MistFold · 移动端预览')
  await expect(page.locator('iframe')).toHaveAttribute('title','MistFold 移动工作台')
  const mobile = page.frameLocator('iframe')
  await expect(mobile.getByRole('link',{name:'MistFold 首页'})).toBeVisible()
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
  await expect(mobile.getByText('MistFold',{exact:true})).toBeInViewport()
  await expect(mobile.getByRole('button',{name:/退出登录/})).toBeInViewport()
  expect(await page.evaluate(()=>document.documentElement.scrollHeight)).toBe(568)
})

test('Liepin shows keyword links and keeps a failed search separate from zero results', async ({page})=>{
  await prepare(page)
  const preset = {...presets[0], city_name:'北京', keywords:'AI产品、产品经理'}
  await page.request.put('/api/config/jobs',{data:{job_presets:[preset],default_job_preset_id:preset.id}})
  const stats = await (await page.request.get('/api/stats')).json()
  const url = 'https://www.liepin.com/zhaopin/?key=AI%E4%BA%A7%E5%93%81&currentPage=1&city=010'
  await page.route('**/api/stats',r=>r.fulfill({json:{...stats,task_phase:'interrupted',
    current_platform:'liepin',interrupted_task_resumable:true,manual_search_url:url}}))
  await page.goto('/dashboard')
  await expect(page.getByRole('heading',{name:'LP 职位页未能打开'})).toBeVisible()
  const link = page.getByRole('link',{name:'在 LP 查看本页'})
  await expect(link).toHaveAttribute('href',url)
  await expect(link).toHaveAttribute('target','_blank')
  for (const keyword of ['AI产品','产品经理']) {
    const href = await page.getByRole('link',{name:keyword,exact:true}).getAttribute('href')
    expect(new URL(href!).searchParams.get('key')).toBe(keyword)
    expect(new URL(href!).searchParams.get('city')).toBe('010')
  }
  for (const width of [1440,390,320]) {
    await page.setViewportSize({width,height:844})
    await expect(link).toBeInViewport()
    await expect(page.getByRole('button',{name:'恢复中断任务'})).toBeInViewport()
    expect(await page.evaluate(()=>document.documentElement.scrollWidth)).toBe(width)
  }
})

test('Liepin delivery interruption preserves recovery on desktop and mobile', async ({page})=>{
  await prepareReadOnly(page)
  const stats = await (await page.request.get('/api/stats')).json()
  const hint = '猎聘职位页未能加载，请查看职位原文后再恢复任务。'
  await page.route('**/api/stats', r=>r.fulfill({json:{...stats, task_phase:'interrupted',
    task_message:hint, current_platform:'liepin', interrupted_task_resumable:true}}))
  await page.goto('/dashboard')
  for (const width of [1440,390,320]) {
    await page.setViewportSize({width,height:844})
    await expect(page.getByRole('heading',{name:'LP 投递已中断'})).toBeVisible()
    await expect(page.getByText('LP 职位页未能加载，请查看职位原文后再恢复任务。',{exact:true})).toBeInViewport()
    await expect(page.getByRole('button',{name:'恢复中断任务'})).toBeInViewport()
    expect(await page.evaluate(()=>document.documentElement.scrollWidth)).toBe(width)
  }
})

test('Liepin chat failures show a safe next step in the record detail', async ({page})=>{
  await prepareReadOnly(page)
  const hint = '未能识别猎聘聊天窗口，程序未发送简历。猎聘可能已自动打招呼，请先查看聊天记录。'
  const row = {id:51,job_title:'产品设计',company:'示例公司',status:'failed',applied_at:'2026-01-07 09:30:00',
    score:80,job_url:'https://www.liepin.com/a/51.shtml',failure_hint:hint}
  await page.route('**/api/records?*',r=>r.fulfill({json:{records:[row],total:1,total_pages:1}}))
  await page.goto('/history?status=failed&record=51')
  const dialog = page.getByRole('dialog',{name:'投递详情'})
  for (const width of [1440,390,320]) {
    await page.setViewportSize({width,height:844})
    await expect(dialog.getByText('未能识别 LP 聊天窗口，程序未发送简历。LP 可能已自动打招呼，请先查看聊天记录。')).toBeInViewport()
    await expect(dialog.getByRole('button',{name:'再次投递'})).toBeInViewport()
    await expect(dialog.getByRole('link',{name:'职位原文'})).toBeInViewport()
    expect(await page.evaluate(()=>document.documentElement.scrollWidth)).toBe(width)
  }
})

test('dark theme is consistent from login through the workspace and its popups', async ({page})=>{
  await page.emulateMedia({colorScheme:'light'})
  await page.goto('/dashboard')
  await expect(page.locator('.welcome form')).toHaveCSS('background-color','rgb(15, 15, 24)')
  await expect(page.getByRole('button',{name:'登录',exact:true})).toHaveCSS('background-color','rgb(0, 229, 204)')
  await prepareReadOnly(page)
  await page.goto('/dashboard')
  for (const width of [1440,390]) {
    await page.setViewportSize({width,height:844})
    await expect(page.locator('body')).toHaveCSS('background-color','rgb(8, 8, 16)')
    await expect(page.locator('.launch')).toHaveCSS('background-color','rgb(21, 21, 31)')
    await page.getByRole('combobox',{name:'本轮搜索方案'}).click()
    await expect(page.getByRole('listbox')).toHaveCSS('background-color','rgb(28, 28, 42)')
    await expect(page.getByRole('option',{selected:true})).toHaveCSS('color','rgb(0, 229, 204)')
    await page.keyboard.press('Escape')
    await page.getByRole('button',{name:'使用指南'}).click()
    await expect(page.getByRole('dialog')).toHaveCSS('background-color','rgb(21, 21, 31)')
    await page.keyboard.press('Escape')
  }
})

test('reconnecting keeps the BS channel and the next search replaces the previous stop log', async ({ page }) => {
  await prepareReadOnly(page)
  const idle = await (await page.request.get('/api/stats')).json()
  const boss = {...idle, current_platform:'boss', task_phase:'review_pending', pending_review_count:2}
  let state = boss
  let publish: (event: object) => void
  await page.routeWebSocket('**/ws/logs', socket => {
    publish = event => socket.send(JSON.stringify(event))
  })
  await page.route('**/api/stats', route => route.fulfill({ json:state }))
  await page.route('**/api/task/status', route => route.fulfill({json:{logs:[
    {time:'09:00:00',level:'info',source:'系统',message:'已停止中断任务'},
  ]}}))
  await page.route('**/api/task/start', route => {
    expect(route.request().postDataJSON()).toMatchObject({platform:'boss', review_first:true})
    state = {...boss, task_running:true, task_phase:'starting'}
    publish({type:'stats_update', data:state})
    publish({type:'log', data:{time:'09:02:00',source:'系统',level:'info',message:'已开始搜索 BS 岗位'}})
    publish({type:'stats_update', data:state})
    return route.fulfill({json:{success:true}})
  })
  await page.goto('/dashboard')
  const logs = page.locator('#activity-log')
  await expect(logs).toContainText('已停止中断任务')
  const channel = page.getByRole('combobox',{name:'选择渠道'})
  await expect(channel).toHaveText('BS')
  state = idle
  await page.getByRole('button',{name:'刷新工作台'}).click()
  await expect(page.locator('.launch')).not.toContainText('个岗位待确认')
  await expect(channel).toHaveText('BS')
  await page.getByRole('button',{name:'开始新任务'}).click()
  await expect(logs).toContainText('已开始搜索 BS 岗位')
  await expect(logs).not.toContainText('已停止中断任务')
})

test('platform aliases cover channel selection, legacy logs, settings and history links', async ({page})=>{
  await prepareReadOnly(page)
  await page.route('**/api/task/status',r=>r.fulfill({json:{logs:[
    {time:'09:00:00',level:'info',source:'系统',message:'猎聘 / Boss 直聘'},
  ]}}))
  await page.route('**/api/records?*',r=>{
    const key = new URL(r.request().url()).searchParams.get('platform')
    const row = {id:51,job_title:'产品经理',company:'示例公司',status:'failed',applied_at:'2026-01-07 09:30:00',
      score:80,job_url:key==='boss'?'https://www.zhipin.com/job_detail/51.html':'https://www.liepin.com/a/51.shtml'}
    return r.fulfill({json:{records:[row],total:1,total_pages:1}})
  })
  for (const width of [1440,390]) {
    await page.setViewportSize({width,height:844})
    await page.goto('/dashboard')
    const channel = page.getByRole('combobox',{name:'选择渠道'})
    for (const name of ['BS','LP']) {
      await channel.click()
      await page.getByRole('option',{name,exact:true}).click()
      await expect(channel).toHaveText(name)
    }
    const toggle = page.getByRole('button',{name:/实时日志/})
    const log = page.locator('#activity-log')
    await expect(toggle).toHaveAttribute('aria-expanded','true')
    await expect(log).toBeVisible()
    await expect(log).toContainText('LP / BS')
    await toggle.click()
    await expect(log).toBeHidden()
    await toggle.press('Enter')
    await expect(log).toBeVisible()
    await expect(page.locator('body')).not.toContainText(/猎聘|BOSS\s*直聘|渠道 [BL]\b/i)
    await page.goto('/config?tab=apply')
    await expect(page.getByText(/BS 有独立的间隔/)).toBeVisible()
    await page.goto('/history?status=failed&platform=boss&record=51')
    await expect(page).toHaveURL(/status=failed&platform=BS&record=51/)
    const dialog = page.getByRole('dialog',{name:'投递详情'})
    await expect(dialog.getByText('BS',{exact:true})).toBeVisible()
    await page.keyboard.press('Escape')
    const filtered = page.waitForRequest(r=>r.url().includes('/api/records?') &&
      new URL(r.url()).searchParams.get('platform') === 'liepin')
    await page.getByRole('button',{name:'LP',exact:true}).click()
    await expect(page).toHaveURL(/status=failed&platform=LP$/)
    await filtered
  }
})

test('match breakdown and job description editing stay inside the dialog without applying', async ({page})=>{
  await prepareReadOnly(page)
  const draft = '搭建知识库并主导智能体项目'
  const match = {ceiling:75, threshold:40, has_resume:false, has_jd:false, parts:[
    {label:'岗位方向',points:38,limit:75,reason:'命中产品经理'}], gaps:['缺少职位描述，补充后可核对具体职责。']}
  const original = {id:1,job_title:'AI产品经理',company:'示例公司',salary:'20-30K',score:38,
    job_url:'https://www.liepin.com/a/1.shtml',status:'pending',applied_at:'2026-12-22 11:30:00',match}
  let current = original
  const other = {...original,id:2,job_title:'商业产品经理',score:45}
  const sends: string[] = []
  await page.route('**/api/review/decision', r=>{sends.push(r.request().url()); return r.abort()})
  await page.route('**/api/review/pending*', r=>r.fulfill({json:{records:[other,current].sort((a,b)=>b.score-a.score),total:2}}))
  await page.route('**/api/records/1/description', r=>{
    if (r.request().method()==='GET') return r.fulfill({json:{description:''}})
    expect(r.request().postDataJSON()).toEqual({description:draft})
    current = {...original,score:88,match:{...match,ceiling:100,has_resume:true,has_jd:true,gaps:[],
      parts:[...match.parts,{label:'项目经历',points:50,limit:50,reason:'智能体、知识库'}]}}
    return r.fulfill({json:current})
  })
  for (const width of [1440,390,320]) {
    current = original
    await page.setViewportSize({width,height:width===320?568:844})
    await page.goto('/review')
    await page.getByRole('button',{name:'AI产品经理',exact:true}).click()
    const dialog = page.getByRole('dialog',{name:'投递详情'})
    await expect(dialog).toContainText('初评 · 最高 75 分')
    await expect(dialog).toContainText('低于最低匹配分 40')
    await dialog.getByRole('button',{name:'补充职位描述'}).click()
    await expect(dialog.getByRole('button',{name:'通过并投递'})).toHaveCount(0)
    await dialog.getByRole('textbox',{name:'职位描述'}).fill(draft)
    await dialog.getByRole('button',{name:'保存并重算'}).click()
    await expect(dialog).toContainText('智能体、知识库')
    await expect(dialog).toContainText('88.0')
    await expect(dialog.getByRole('button',{name:'通过并投递'})).toBeInViewport()
    expect(await dialog.evaluate(el=>el.scrollWidth-el.clientWidth)).toBe(0)
    await page.keyboard.press('Escape')
    await expect(page.locator('.record-job').first()).toHaveText('AI产品经理')
    expect(await page.evaluate(()=>document.documentElement.scrollWidth)).toBe(width)
  }
  expect(sends).toEqual([])
})

for (const channel of ['LP','BS']) test('unconfirmed ' + channel + ' delivery can only be reconciled locally, never retried', async ({page})=>{
  await prepareReadOnly(page)
  const row = {id:120,job_title:'产品负责人',company:'示例公司',status:'unconfirmed',applied_at:'2026-12-25 19:49:44',
    score:85,job_url:channel === 'BS' ? 'https://www.zhipin.com/job_detail/120.html' : 'https://www.liepin.com/a/120.shtml'}
  const posts:string[]=[]
  await page.route('**/api/records?*',r=>r.fulfill({json:{records:[row],total:1,total_pages:1}}))
  await page.route('**/api/records/**',r=>{
    if (r.request().method() === 'POST') posts.push(new URL(r.request().url()).pathname)
    row.status='success'
    return r.fulfill({json:{success:true}})
  })
  const overview = await (await page.request.get('/api/overview')).json()
  await page.route('**/api/overview',r=>r.fulfill({json:{...overview,totals:{...overview.totals,unconfirmed:1},recent:[row]}}))
  for (const width of [1440,390,320]) {
    row.status='unconfirmed'
    posts.length=0
    await page.setViewportSize({width,height:width===320?568:844})
    await page.goto('/dashboard')
    await page.getByRole('link',{name:'查看记录',exact:true}).click()
    await expect(page).toHaveURL(/status=unconfirmed/)
    await expect(page.locator('.record-status')).toHaveText('待核实')
    await expect(page.getByRole('checkbox')).toHaveCount(0)
    await page.getByRole('button',{name:'查看详情 产品负责人'}).click()
    const dialog=page.getByRole('dialog')
    await expect(dialog).toContainText('系统不会重复发送')
    await expect(dialog).toContainText('请在 ' + channel)
    await expect(dialog.getByText('再次投递')).toHaveCount(0)
    await expect(dialog.getByRole('button',{name:'标记已投递'})).toBeInViewport()
    await dialog.getByRole('button',{name:'标记已投递'}).click()
    await expect(dialog).toContainText('只更新本地记录')
    await expect(dialog).toContainText('已在 ' + channel + ' 确认投递成功？')
    if (channel === 'BS') {
      await expect(dialog).toContainText('你发出的模板招呼语')
      await expect(dialog).toContainText('仅打开聊天窗口或输入草稿不算投递成功')
      await expect(dialog).not.toContainText('简历卡片')
    } else await expect(dialog).toContainText('简历卡片')
    expect(posts).toEqual([])
    await dialog.getByRole('button',{name:'确认已投递'}).click()
    await expect(page.getByRole('status').filter({hasText:'仅更新了本地记录'})).toBeVisible()
    expect(posts).toEqual(['/api/records/120/confirm-delivery'])
    expect(await page.evaluate(()=>document.documentElement.scrollWidth)).toBe(width)
  }
})
