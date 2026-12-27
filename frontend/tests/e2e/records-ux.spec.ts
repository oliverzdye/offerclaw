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
    if (path === '/api/records') {
      const offset = (Number(url.searchParams.get('page')) - 1) * 15
      return route.fulfill({json:{records:jobs.slice(offset, offset + 15),total_pages:Math.ceil(jobs.length / 15),total:jobs.length}})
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
