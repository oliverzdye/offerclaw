import { expect, test, type Page } from '@playwright/test'

function job(id: number, channel = 'BS') {
  return {
    id, job_title: '产品经理 ' + id, company: '示例团队', status: 'pending',
    applied_at: '2026-12-25 15:58:01', score: 90 - id, location: '上海',
    job_url: channel === 'BS' ? 'https://www.zhipin.com/job_detail/' + id + '.html'
      : channel === 'LP' ? 'https://www.liepin.com/a/' + id + '.shtml' : '',
  }
}

// All reads and actions in this suite resolve locally, including account lookup.
async function fixture(page: Page, jobs = Array.from({ length: 18 }, (_, i) => job(i + 1))) {
  const posts: unknown[] = []
  const reads: string[] = []
  await page.route('**/api/**', route => {
    const request = route.request()
    const url = new URL(request.url())
    const path = url.pathname
    if (request.method() !== 'GET') {
      posts.push([path, request.postDataJSON()])
      return route.fulfill({json:{success:true}})
    }
    reads.push(path)
    if (path === '/api/auth/me') return route.fulfill({json:{email:'records@example.org'}})
    if (path === '/api/config') return route.fulfill({json:{apply:{dry_run:true}}})
    if (path === '/api/stats') return route.fulfill({json:{pending_review_count:jobs.length,latest_pending_review_count:1}})
    if (path === '/api/review/pending') return route.fulfill({json:{records:jobs}})
    if (path === '/api/records' || path === '/api/records_retryable_ids') {
      const search = url.searchParams
      const q = search.get('q')?.toLowerCase() || ''
      const status = search.get('status') || search.get('include_status')
      const platform = search.get('platform')
      const filtered = jobs.filter(row => (!status || status === row.status) &&
        (!platform || row.job_url.includes(platform === 'boss' ? 'zhipin.com/' : 'liepin.com/')) &&
        row.applied_at.startsWith(search.get('date') || '') &&
        [row.company,row.job_title,row.location].some(field => field.toLowerCase().includes(q)))
      if (path === '/api/records_retryable_ids') return route.fulfill({json:{search_applied:!!q,record_ids:filtered.map(row => row.id)}})
      const offset = (Number(url.searchParams.get('page')) - 1) * 15
      return route.fulfill({json:{search_applied:!!q,records:filtered.slice(offset, offset + 15),total_pages:Math.ceil(filtered.length / 15),total:filtered.length}})
    }
    if (path.endsWith('/description')) return route.fulfill({json:{description:''}})
    const row = jobs.find(job => path === '/api/records/' + job.id)
    if (row) return route.fulfill({json:row})
    return route.fulfill({status:404,json:{detail:'private diagnostics'}})
  })
  return { posts, reads }
}

test('history resolves off-page links and takes the same job to its review page', async ({page}) => {
  const { posts, reads } = await fixture(page)
  const detail = page.getByRole('dialog', {name:'投递详情'})
  for (const width of [1440,390,320]) {
    await page.setViewportSize({width,height:width === 320 ? 568 : 844})
    await page.goto('/history?record=18')
    await expect(detail).toContainText('产品经理 18')
    await detail.getByRole('link', {name:'前往待确认'}).click()
    await expect(detail.getByRole('button', {name:'通过并投递'})).toBeInViewport()
    await expect(detail).toContainText('产品经理 18')
    await page.keyboard.press('Escape')
    await expect(page).toHaveURL('/review?page=2')
    await expect(page.locator('.record-job')).toHaveCount(3)
    await page.goBack()
    await expect(detail).toContainText('产品经理 18')
    await page.keyboard.press('Escape')
    await expect(page).toHaveURL('/history')
    await page.getByRole('button', {name:'下一页'}).click()
    await expect(page).toHaveURL('/history?page=2')
    await page.getByRole('button', {name:'查看详情 产品经理 17'}).click()
    await expect(detail).toContainText('产品经理 17')
    await page.goBack()
    await expect(detail).toHaveCount(0)
    await expect(page).toHaveURL('/history?page=2')
    await expect(page.locator('.record-job')).toHaveCount(3)
    expect(await page.evaluate(() => document.documentElement.scrollWidth)).toBe(width)
  }
  expect(reads).not.toContain('/api/records/17')
  expect(posts).toEqual([])
})

test('review preserves private searches and page on Back, clears selection when the filter changes', async ({page}) => {
  const { posts } = await fixture(page)
  await page.goto('/review')
  const input = page.getByRole('textbox', {name:'搜索职位、公司或地点'})
  await input.pressSequentially('示例团队')
  await expect(input).toHaveValue('示例团队')
  await page.getByRole('button', {name:'BS', exact:true}).click()
  await page.getByRole('button', {name:'下一页'}).click()
  await expect(page).toHaveURL('/review?platform=BS&page=2')
  await page.getByRole('checkbox', {name:'选择 产品经理 17'}).check()
  await page.getByRole('button', {name:'产品经理 17',exact:true}).click()
  await expect(page.getByRole('dialog')).toBeVisible()
  await page.goBack()
  await expect(page.getByText('已选 1 条')).toBeVisible()
  await page.goBack()
  await expect(page).toHaveURL('/review?platform=BS')
  await expect(page.getByText('已选 1 条')).toBeVisible()
  await page.goBack()
  await expect(page).toHaveURL('/review')
  await expect(page.getByText('已选 1 条')).toHaveCount(0)
  await expect(input).toHaveValue('示例团队')
  expect(posts).toEqual([])
})

test('mixed review selection keeps only the chosen platform before a confirmed simulation', async ({page}) => {
  const jobs = Array.from({length:18}, (_,index) => job(index + 1, index % 2 ? 'LP' : 'BS'))
  const { posts } = await fixture(page, [...jobs, job(19, '')])
  for (const width of [1440,390,320]) {
    posts.length = 0
    await page.setViewportSize({width,height:width === 320 ? 568 : 844})
    await page.goto('/review')
    await page.getByRole('button', {name:'跨页全选'}).click()
    const bar = page.locator('.record-selection')
    await expect(bar).toContainText('1 条无有效链接')
    await expect(bar.getByRole('button', {name:'通过并投递'})).toHaveCount(0)
    await bar.getByRole('button', {name:'仅选 LP · 9'}).click()
    await expect(bar).toContainText('含其他页 2 条')
    await bar.getByRole('button', {name:'通过并投递'}).click()
    const dialog = page.getByRole('dialog')
    await expect(dialog).toContainText('含其他页 2 条')
    await expect(dialog).toContainText('LP')
    expect(posts).toEqual([])
    await dialog.getByRole('button', {name:'开始模拟'}).click()
    await expect(page.locator('.record-notice')).toContainText('已开始模拟投递')
    expect(posts).toEqual([['/api/review/decision',{record_ids:[2,4,6,8,10,12,14,16,18],decision:'approved',dry_run:true}]])
    expect(await page.evaluate(() => document.documentElement.scrollWidth)).toBe(width)
  }
})

test('review blocks a busy workspace and preserves selection on a changed task', async ({page}) => {
  await fixture(page, [job(1)])
  let finish!: () => void
  const finished = new Promise<void>(resolve => { finish = resolve })
  let busy = true
  await page.route('**/api/stats', async route => {
    // The busy action requests a fresh status. Complete that request only
    // after the user has seen the notice, without racing the polling timer.
    if (!busy) await finished
    return route.fulfill({json:{pending_review_count:1, task_key:'original', task_running:busy}})
  })
  const submissions: string[] = []
  await page.route('**/api/review/decision', route => {
    submissions.push(route.request().headers()['x-mistfold-task'])
    return route.fulfill({status:409,json:{detail:'任务已变化，请核对当前进度后再操作'}})
  })
  await page.goto('/review')
  await expect(page.getByLabel('任务运行中')).toHaveCount(1)
  busy = false
  const check = page.getByRole('checkbox', {name:'选择 产品经理 1'})
  await check.check()
  const send = page.locator('.record-selection').getByRole('button',{name:'通过并投递'})
  await send.click()
  await expect(page.locator('.record-notice')).toContainText('当前任务尚未结束')
  expect(submissions).toEqual([])
  finish()
  await expect(page.getByLabel('任务运行中')).toHaveCount(0)
  await send.click()
  await page.getByRole('button', {name:'开始模拟'}).click()
  await expect(page.locator('.record-notice')).toContainText('本次没有提交')
  await expect(check).toBeChecked()
  expect(submissions).toEqual(['original'])
})

test('large review queues support direct page jumps and keep checks through sorting and detail Back', async ({page}) => {
  const {posts} = await fixture(page, Array.from({length:408}, (_,i) => job(i + 1)))
  for (const width of [1440,390,320]) {
    await page.setViewportSize({width,height:width === 320 ? 568 : 844})
    await page.goto('/review')
    const jump = page.getByRole('combobox', {name:'跳转页码'})
    await expect(jump).toBeInViewport()
    await jump.press('End')
    await jump.press('Enter')
    await expect(page).toHaveURL('/review?page=28')
    const check = page.getByRole('checkbox', {name:'选择 产品经理 408'})
    await check.check()
    await page.getByRole('combobox', {name:'排序方式'}).click()
    await page.getByRole('option', {name:'最新优先'}).click()
    await expect(page.locator('.record-job').first()).toHaveText('产品经理 408')
    await expect(check).toBeChecked()
    await page.locator('.record-job').first().click()
    await expect(page.getByRole('dialog')).toContainText('产品经理 408')
    await page.goBack()
    await expect(check).toBeChecked()
    expect(await page.evaluate(() => document.documentElement.scrollWidth)).toBe(width)
  }
  expect(posts).toEqual([])
})

test('a deep review link returns to the exact job and a new search from page 27 survives Back', async ({page}) => {
  await fixture(page, Array.from({length:408}, (_,i) => job(i + 1)))
  await page.setViewportSize({width:390,height:844})
  await page.goto('/review?record=405')
  await expect(page.getByRole('dialog')).toContainText('产品经理 405')
  await page.keyboard.press('Escape')
  await expect(page).toHaveURL('/review?page=27')
  const job405 = page.getByRole('button',{name:'产品经理 405',exact:true})
  await expect(job405).toBeInViewport()
  await expect(job405).toBeFocused()
  const input = page.getByRole('textbox',{name:'搜索职位、公司或地点'})
  await input.fill('405')
  await expect(page).toHaveURL('/review')
  await job405.click()
  await expect(page.getByRole('dialog')).toContainText('产品经理 405')
  await page.goBack()
  await expect(input).toHaveValue('405')
  await expect(page.locator('.record-job')).toHaveCount(1)
})

test('a service that ignores search never offers unfiltered jobs for bulk retry', async ({page}) => {
  await fixture(page)
  await page.route('**/api/records?*', route => route.fulfill({json:{
    records:[{...job(1),status:'failed'}],total:40,total_pages:3,
  }}))
  await page.goto('/history?status=failed&platform=BS')
  await page.getByRole('textbox',{name:'搜索职位、公司或地点'}).fill('另一家公司')
  await expect(page.getByRole('alert')).toContainText('请清空搜索')
  await expect(page.locator('.record-table')).toHaveCount(0)
  await page.getByRole('button',{name:'清空搜索'}).click()
  await expect(page.locator('.record-table')).toBeVisible()
})

test('history search resets pages and restricts cross-page retry to the same literal query', async ({page}) => {
  const jobs = Array.from({length:420}, (_,i) => ({
    ...job(i + 1), status:'failed', company:(i + 1) % 20 ? '示例 XYZA' : '示例 _%A',
  }))
  const {posts} = await fixture(page,jobs)
  await page.setViewportSize({width:390,height:844})
  const url = '/history?status=failed&date=2026-12-25&platform=BS'
  await page.goto(url + '&page=28')
  await page.getByRole('checkbox',{name:'选择本页'}).check()
  const input = page.getByRole('textbox',{name:'搜索职位、公司或地点'})
  await input.fill(' _%a ')
  await expect(page.locator('.record-selection')).toHaveCount(0)
  await expect(page).toHaveURL(url)
  await expect(page.locator('.record-summary')).toContainText('共 21 条')
  const ids = page.waitForRequest(r => r.url().includes('/api/records_retryable_ids?'))
  await page.getByRole('button',{name:'跨页全选可重投'}).click()
  expect(Object.fromEntries(new URL((await ids).url()).searchParams)).toEqual({
    platform:'boss', date:'2026-12-25', include_status:'failed', q:'_%a',
  })
  await page.getByRole('combobox',{name:'跳转页码'}).click()
  await page.getByRole('option',{name:'第 2 页'}).click()
  await page.getByRole('button',{name:'查看详情 产品经理 420'}).click()
  await expect(page.getByRole('dialog')).toContainText('产品经理 420')
  await page.goBack()
  await expect(page).toHaveURL(url + '&page=2')
  await expect(input).toHaveValue(' _%a ')
  await expect(page.getByText('已选 21 条')).toBeVisible()
  await page.getByRole('button',{name:'再次投递'}).click()
  await expect(page.getByRole('dialog')).toContainText('含其他页 15 条')
  expect(posts).toEqual([])
  await page.getByRole('button',{name:'开始模拟'}).click()
  await expect(page.locator('.record-notice')).toContainText('已开始模拟投递')
  expect(posts).toEqual([['/api/records/retry',{
    record_ids:Array.from({length:21}, (_,i) => 20 * (i+1)), dry_run:true, platform:'boss',
  }]])
  await page.getByRole('button',{name:'清空搜索'}).click()
  await expect(page).toHaveURL(url)
  await expect(page.locator('.record-summary')).toContainText('共 420 条')
  await expect(input).toBeFocused()
})

test('history narrows mixed channels across pages and retains checks after a single retry', async ({page}) => {
  const jobs = Array.from({length:18}, (_,i) => ({...job(i + 1, i % 2 ? 'LP' : 'BS'), status:'failed'}))
  const {posts} = await fixture(page, jobs)
  await page.setViewportSize({width:320,height:568})
  await page.goto('/history?status=failed')
  await page.getByRole('checkbox',{name:'选择本页'}).check()
  await page.getByRole('button',{name:'下一页'}).click()
  await page.getByRole('checkbox',{name:'选择 产品经理 18'}).check()
  const bar = page.locator('.record-selection')
  await expect(bar.getByRole('button',{name:'再次投递'})).toHaveCount(0)
  await bar.getByRole('button',{name:'仅选 LP · 8'}).click()
  await expect(bar).toContainText('含其他页 7 条')
  await page.getByRole('button',{name:'查看详情 产品经理 18'}).click()
  await page.getByRole('dialog').getByRole('button',{name:'再次投递'}).click()
  await page.getByRole('button',{name:'开始模拟'}).click()
  await expect(bar).toContainText('已选 7 条')
  await bar.getByRole('button',{name:'再次投递'}).click()
  await expect(page.getByRole('dialog')).toContainText('LP · 含其他页 7 条')
  await page.getByRole('button',{name:'开始模拟'}).click()
  await expect(bar).toHaveCount(0)
  expect(posts).toEqual([
    ['/api/records/retry',{record_ids:[18],dry_run:true,platform:'liepin'}],
    ['/api/records/retry',{record_ids:[2,4,6,8,10,12,14],dry_run:true,platform:'liepin'}],
  ])
  expect(await page.evaluate(() => document.documentElement.scrollWidth)).toBe(320)
})

test('editing a job survives a polling interval and accidental dismissal', async ({page}) => {
  await page.clock.install()
  const { posts, reads } = await fixture(page)
  await page.goto('/review')
  await page.locator('.record-job').first().click()
  await page.getByRole('button', {name:'补充职位描述'}).click()
  const draft = page.getByRole('textbox', {name:'职位描述'})
  await draft.fill('负责业务规划')
  const requests = reads.filter(p => p === '/api/review/pending').length
  await page.clock.fastForward(6500)
  expect(reads.filter(p => p === '/api/review/pending')).toHaveLength(requests)
  await page.keyboard.press('Escape')
  const discard = page.getByRole('dialog', {name:'放弃未保存的职位描述？'})
  await discard.getByRole('button', {name:'取消'}).click()
  await expect(draft).toHaveValue('负责业务规划')
  await page.getByRole('button', {name:'关闭详情'}).click()
  await discard.getByRole('button', {name:'放弃修改'}).click()
  await expect(page.getByRole('dialog')).toHaveCount(0)
  await page.locator('.record-job').first().click()
  await expect(page.getByRole('button', {name:'补充职位描述'})).toBeVisible()
  await expect(draft).toHaveCount(0)
  expect(posts).toEqual([])
})

test('Back restores only the matching job draft until it is cancelled, saved, discarded or reloaded', async ({page}) => {
  const {posts} = await fixture(page, [job(1), job(2)])
  const saves: unknown[] = []
  await page.route('**/api/records/1/description', route => {
    if (route.request().method() === 'GET') return route.fulfill({json:{description:'原文'}})
    saves.push(route.request().postDataJSON())
    return route.fulfill({json:job(1)})
  })
  await page.setViewportSize({width:390,height:844})
  await page.goto('/review')
  const first = page.getByRole('button', {name:'产品经理 1',exact:true})
  const edit = page.getByRole('button', {name:'补充职位描述'})
  const draft = page.getByRole('textbox', {name:'职位描述'})
  for (const action of ['取消','保存并重算','放弃修改','刷新']) {
    await first.click()
    await edit.click()
    await expect(draft).toHaveValue('原文')
    await draft.fill('产品规划草稿')
    await page.goBack()
    await expect(page).toHaveURL('/review')
    await page.getByRole('button', {name:'产品经理 2',exact:true}).click()
    await expect(edit).toBeVisible()
    await page.keyboard.press('Escape')
    await page.getByRole('link', {name:'查看历史记录'}).click()
    await first.click()
    await expect(draft).toHaveValue('产品规划草稿')
    await expect(page.getByText(/已恢复未保存的职位描述/)).toBeVisible()
    await expect(page.getByRole('link', {name:'前往待确认'})).toHaveCount(0)
    if (action === '刷新') {
      await page.reload()
      await expect(edit).toBeVisible()
      await page.keyboard.press('Escape')
    } else if (action === '放弃修改') {
      await page.keyboard.press('Escape')
      await page.getByRole('button', {name:action}).click()
    } else {
      await page.getByRole('button', {name:action, exact:true}).click()
      await expect(edit).toBeVisible()
      await page.keyboard.press('Escape')
    }
    await page.getByRole('link', {name:'查看待确认',exact:true}).click()
    await first.click()
    await expect(edit).toBeVisible()
    await page.keyboard.press('Escape')
    await expect(page).toHaveURL('/review')
  }
  expect(saves).toEqual([{description:'产品规划草稿'}])
  expect(posts).toEqual([])
})

test('ignoring one position leaves other checked positions intact', async ({page}) => {
  const {posts} = await fixture(page, [job(1), job(2)])
  await page.goto('/review')
  await page.getByRole('checkbox', {name:'选择本页'}).check()
  await page.getByRole('row').filter({hasText:'产品经理 2'}).getByRole('button', {name:'忽略'}).click()
  await page.getByRole('button', {name:'确认忽略'}).click()
  await expect(page.getByText('已选 1 条')).toBeVisible()
  await expect(page.getByRole('checkbox', {name:'选择 产品经理 1'})).toBeChecked()
  await expect(page.getByRole('checkbox', {name:'选择 产品经理 2'})).toHaveCount(0)
  expect(posts).toEqual([['/api/review/decision',{record_ids:[2],decision:'rejected'}]])
})

test('history explains chart outcomes and clears the status without losing the date or platform', async ({page}) => {
  await fixture(page, [])
  const url = '/history?date=2026-12-25&platform=LP&status=outcomes'
  const result = page.waitForRequest(r => r.url().includes('/api/records?') && new URL(r.url()).searchParams.get('status') === 'outcomes')
  await page.goto(url)
  await result
  await expect(page.getByRole('combobox', {name:'投递状态'})).toContainText('投递结果')
  await page.getByRole('button', {name:'查看当天全部状态'}).click()
  const next = new URL(page.url()).searchParams
  expect(next.get('date')).toBe('2026-12-25')
  expect(next.get('platform')).toBe('LP')
  expect(next.has('status')).toBeFalsy()
  await page.goto('/history?record=123')
  await expect(page.getByRole('alert')).toContainText('暂时无法打开这条记录')
  await expect(page.locator('body')).not.toContainText('private diagnostics')
})
