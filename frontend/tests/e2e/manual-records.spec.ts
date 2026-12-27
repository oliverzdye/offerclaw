import { expect, test, type Page, type Cookie } from '@playwright/test'

const imported = {
  id: 41, job_title: '产品设计师', company: '示例公司', status: 'pending',
  job_url: 'https://www.zhipin.com/job_detail/example.html', manual_only: true,
  salary: '20-30K', location: '杭州', score: 73, applied_at: '2026-01-02 12:00:00',
  message: '您好，想了解一下贵公司的产品设计师岗位。',
}

// Only the mutation-free mocks share a temporary test account.
let fixtureCookies: Cookie[] | undefined
async function prepare(page: Page) {
  if (fixtureCookies) await page.context().addCookies(fixtureCookies)
  else {
    const account = await page.request.post('/api/auth/register', { data: {
      email: 'manual-' + Date.now() + '@example.org', password: 'test-password',
    }})
    expect(account.ok()).toBeTruthy()
    fixtureCookies=await page.context().cookies()
  }
  // All new tabs resolve to a local fixture. No system clipboard access or remote site requests.
  await page.context().route('https://www.zhipin.com/**', route => route.fulfill({
    contentType: 'text/html', body: '<title>Local job</title>',
  }))
  const writes: string[] = []
  await page.exposeFunction('copyForTest', (text: string) => { writes.push(text) })
  await page.addInitScript(() => {
    Object.defineProperty(navigator, 'clipboard', { configurable: true, value: {
      writeText: (window as Window & {copyForTest?: (value: string) => Promise<void>}).copyForTest,
    }})
  })
  return writes
}

test('imported jobs are manually reviewed, copied and marked sent without starting an automated task', async ({page, context}) => {
  const writes = await prepare(page)
  let sent = false
  const posts: [string,string|null][] = []
  await page.route('**/api/**', route => {
    const req = route.request()
    const path = new URL(req.url()).pathname
    if (req.method() === 'POST') {
      posts.push([path, req.postData()])
      if (path !== '/api/boss/manual/41/sent') return route.abort()
      sent = true
      return route.fulfill({json:{success:true}})
    }
    if (path === '/api/review/pending') return route.fulfill({json:{records:sent ? [] : [imported]}})
    if (path === '/api/records') return route.fulfill({
      json:{records:[{...imported, status:sent ? 'success' : 'pending'}], total:1, total_pages:1},
    })
    return route.continue()
  })
  const detail = page.getByRole('dialog', {name:'投递详情'})
  for (const width of [1440,390,320]) {
    sent = false
    writes.length = posts.length = 0
    await page.setViewportSize({width, height:width === 320 ? 568 : 844})
    await page.goto('/review')
    await page.getByRole('button', {name:'手动处理'}).click()
    await expect(page.locator('.record-table .checkbox')).toHaveCount(0)
    await expect(detail).toContainText('工作台不会代发')
    await expect(detail).toContainText('点击「立即沟通」并发送模板招呼语')
    await expect(detail).toContainText(imported.message)
    await expect(detail.getByText('通过并投递')).toHaveCount(0)
    await detail.getByRole('button', {name:'复制招呼语'}).click()
    await expect(detail.getByRole('status')).toHaveText('已复制')
    expect(writes).toEqual([imported.message])
    const link = detail.getByRole('link', {name:'打开职位'})
    await expect(link).toBeInViewport()
    const [tab] = await Promise.all([context.waitForEvent('page'), link.click()])
    await expect(tab).toHaveURL(imported.job_url)
    await expect(tab).toHaveTitle('Local job')
    expect(await tab.evaluate(() => window.opener === null)).toBe(true)
    await tab.close()
    expect(await detail.evaluate(el => el.scrollWidth - el.clientWidth)).toBe(0)
    await detail.getByRole('button', {name:'标记已投递'}).click()
    const confirm = page.getByRole('dialog', {name:'已在 BS 手动发出招呼语？'})
    await expect(confirm).toContainText('只更新本地记录，不会重复发送')
    await expect(confirm).not.toContainText('简历卡片')
    expect(posts).toEqual([])
    await confirm.getByRole('button', {name:'确认已投递'}).click()
    await expect(page.getByText('暂无待确认')).toBeVisible()
    expect(posts).toEqual([['/api/boss/manual/41/sent', null]])
    await page.goto('/history?status=success&record=41')
    await expect(detail).toContainText('由你手动标记为投递成功')
    await expect(detail.getByRole('button', {name:/再次投递|标记已投递|开始投递/})).toHaveCount(0)
    await page.keyboard.press('Escape')
    await expect(detail).toBeHidden()
    await expect(page.locator('.record-status')).toHaveText('投递成功')
    expect(await page.evaluate(() => document.documentElement.scrollWidth)).toBe(width)
  }
})

test('mixed batches omit manual jobs across pages and skip only the chosen manual job', async ({page}) => {
  await prepare(page)
  const rows = Array.from({length:15}, (_,i) => ({
    ...imported,id:i+1,manual_only:false,job_title:'测试岗位' + (i+1),
    job_url:'https://www.zhipin.com/job_detail/job' + (i+1) + '.html',
  }))
  let records = [imported, ...rows, {...imported,id:42,job_title:'视觉设计师'}]
  const posts: unknown[] = []
  await page.route('**/api/**', route => {
    const req = route.request()
    const path = new URL(req.url()).pathname
    if (req.method() === 'POST') {
      posts.push([path, req.postData() && req.postDataJSON()])
      if (path !== '/api/review/decision') return route.abort()
      records = records.filter(row => row.id !== imported.id)
      return route.fulfill({json:{success:true}})
    }
    if (path === '/api/review/pending') return route.fulfill({json:{records}})
    return route.continue()
  })
  await page.goto('/review')
  await page.getByRole('checkbox', {name:'选择本页'}).check()
  await expect(page.getByText('已选 14 条')).toBeVisible()
  await page.getByRole('button', {name:'跨页全选'}).click()
  await expect(page.getByText('已选 15 条')).toBeVisible()
  await page.getByRole('button', {name:'通过并投递'}).click()
  await expect(page.getByRole('dialog')).toContainText('投递 15 个岗位')
  await page.getByRole('button', {name:'取消', exact:true}).click()
  await page.getByRole('button', {name:'取消全部选择'}).click()
  await page.evaluate(() => Object.defineProperty(navigator, 'clipboard', {value:undefined}))
  await page.getByRole('button', {name:'手动处理'}).click()
  await page.getByRole('button', {name:'复制招呼语'}).click()
  await expect(page.getByRole('alert')).toContainText('手动复制')
  await page.getByRole('button', {name:'跳过',exact:true}).click()
  expect(posts).toEqual([])
  await page.getByRole('button', {name:'确认跳过'}).click()
  await expect(page.getByText('已忽略 1 条记录。')).toBeVisible()
  expect(posts).toEqual([['/api/review/decision', {record_ids:[41],decision:'rejected'}]])
})
