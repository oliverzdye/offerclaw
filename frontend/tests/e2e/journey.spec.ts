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

test('BS login checks distinguish blocked, verification and login states without rendering diagnostics', async ({page})=>{
  await prepareReadOnly(page)
  let status = ''
  await page.route('**/api/boss/check', route => route.fulfill({
    json:{success:status==='ready',status,message:'private diagnostic'},
  }))
  for (const width of [1440,390]) {
    await page.setViewportSize({width,height:844})
    await page.goto('/dashboard')
    await page.getByRole('combobox',{name:'选择渠道'}).click()
    await page.getByRole('option',{name:'BS',exact:true}).click()
    const check = page.getByRole('button',{name:'检查登录'})
    for (const [state,hint] of [
      ['blocked','BS 暂时限制访问'],['verification','BS 需要安全验证'],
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
    posts.push(path)
    state = {...stats, current_platform:'boss',task_phase:'interrupted',task_message:resumable ? clear : blocked,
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
    await expect(page.getByRole('button',{name:'已登录，继续'})).toHaveCount(0)
    const confirm = page.getByRole('button',{name:'已完成验证'})
    await expect(confirm).toBeInViewport()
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
    expect(posts).toEqual(['/api/task/confirm-login'])
    expect(await page.evaluate(()=>document.documentElement.scrollWidth)).toBe(width)
  }
})

test('mobile preview confines navigation and dialogs to the phone viewport',async ({page})=>{
  await prepare(page)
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
  await prepare(page)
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
  await prepare(page)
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
  await prepare(page)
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

test('platform aliases cover channel selection, legacy logs, settings and history links', async ({page})=>{
  await prepare(page)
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
    await page.getByRole('button',{name:/实时日志/}).click()
    await expect(page.locator('#activity-log')).toContainText('LP / BS')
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
  await prepare(page)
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
    if (channel === 'BS') await expect(dialog).toContainText('只发了招呼语')
    expect(posts).toEqual([])
    await dialog.getByRole('button',{name:'确认已投递'}).click()
    await expect(page.getByRole('status').filter({hasText:'未重复发送简历'})).toBeVisible()
    expect(posts).toEqual(['/api/records/120/confirm-delivery'])
    expect(await page.evaluate(()=>document.documentElement.scrollWidth)).toBe(width)
  }
})
