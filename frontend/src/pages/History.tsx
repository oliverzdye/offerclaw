import { apiFetch } from '../apiFetch'
import { useEffect, useRef, useState } from 'react'
import { RefreshCw, X } from 'lucide-react'
import Choice from '../components/Choice'
import { platformKey, platforms } from '../platforms'
import RecordDate, { validDate } from '../components/RecordDate'
import RecordTable, { statuses } from '../components/RecordTable'
import { recordPlatform, useRecordActions } from '../components/RecordActions'
import { pageSize, PlatformFilter, RecordPage, RecordSearch, RecordState, singleChannel, useRecordFilters, useRecordRoute } from '../components/RecordViews'
import type { ApplyRecord, PaginatedResponse } from '../types'

const statusChoices = [
  { value: '', label: '全部状态' },
  { value: 'outcomes', label: '投递结果' },
  ...Object.entries(statuses).map(([value, label]) => ({ value, label })),
]
type Channel = ReturnType<typeof recordPlatform>

export default function History() {
  const { params, filter, filtering, search, replace } = useRecordFilters()
  const [busy, setBusy] = useState(false)
  const [reload, setReload] = useState(0)
  const status = statusChoices.find(choice => choice.value === params.get('status'))?.value || ''
  const routePlatform = platformKey(params.get('platform'))
  const platform = singleChannel ? 'liepin' : routePlatform
  useEffect(() => {
    if (!routePlatform || params.get('platform') === platforms[routePlatform]) return
    replace({ platform: platforms[routePlatform] })
  }, [params, routePlatform, replace])
  const date = validDate(params.get('date') || '')
  const keyword = search.trim()
  const [settled, setSettled] = useState(keyword)
  useEffect(() => {
    if (!keyword) return setSettled('')
    const timer = window.setTimeout(() => setSettled(keyword), 250)
    return () => window.clearTimeout(timer)
  }, [keyword])
  const filters = new URLSearchParams()
  if (status) filters.set('status', status)
  if (platform) filters.set('platform', platform)
  if (date) filters.set('date', date)
  if (keyword) filters.set('q', keyword)
  const query = filters.toString()
  const reset = () => filter({status:'', date:'', platform:''}, '')
  const filtered = status || date || (!singleChannel && platform)

  function change(key: string, value: string) {
    if ((filters.get(key) || '') === value) return
    const selected = key === 'platform' && platformKey(value)
    filter({ [key]: selected ? platforms[selected] : value })
  }

  return (
    <RecordPage>
      <div className="card record-panel">
        <div className={'record-filters is-history' + (singleChannel ? ' is-single' : '')}>
          <RecordSearch value={search} onChange={value => filter({}, value)} disabled={busy} />
          <Choice label="投递状态" value={status} options={statusChoices} disabled={busy}
            onChange={value => change('status', value)} />
          <RecordDate value={date} disabled={busy} onChange={value => change('date', value)} />
          <PlatformFilter value={platform} disabled={busy} onChange={value => change('platform', value)} />
          {filtered && <button className="record-link" disabled={busy} onClick={reset}>重置</button>}
          <button className="btn btn-secondary icon-button" aria-label="刷新" title="刷新" disabled={busy}
            onClick={() => setReload(n => n + 1)}><RefreshCw size={16} /></button>
        </div>
        {status === 'outcomes' && <div className="record-outcomes">
          <span>仅显示成功、失败、模拟和待核实的记录。</span>
          <button className="record-link" disabled={busy} onClick={() => change('status', '')}>
            {date ? '查看当天全部状态' : '查看全部状态'}
          </button>
        </div>}
        {/* Remove stale rows and their actions immediately, even while debouncing the next query. */}
        {filtering || keyword && keyword !== settled ? <RecordState loading failed={false} refresh={reset} /> :
          <HistoryList key={query + ':' + reload} query={query} reset={filtered || keyword ? reset : undefined} setBusy={setBusy} />}
      </div>
    </RecordPage>
  )
}

function HistoryList({ query, reset, setBusy }: {
  query: string
  reset?: () => void
  setBusy: (busy: boolean) => void
}) {
  const { page, setPage, recordId, close } = useRecordRoute()
  const params = new URLSearchParams(query)
  const status = params.get('status')
  const platform = platformKey(params.get('platform'))
  const scope = status === 'approved' ? 'approved' : !status || status === 'failed' || status === 'outcomes' ? 'failed' : ''
  const [reload, setReload] = useState(0)
  const [result, setData] = useState<PaginatedResponse<ApplyRecord> | null>(null)
  const [unsupported, setUnsupported] = useState(false)
  const data = result?.page === page ? result : null
  const [failed, setFailed] = useState(false)
  const [selected, setSelected] = useState(new Map<number, Channel>())
  const [selecting, setSelecting] = useState(false)
  const anchor = useRef<HTMLDivElement>(null)
  const selectRequest = useRef<AbortController>()
  const actions = useRecordActions(ids => {
    setSelected(prev => {
      const next = new Map(prev)
      for (const id of ids) next.delete(id)
      return next
    })
    refresh()
  })

  function refresh() {
    setFailed(false)
    setData(null)
    setReload(n => n + 1)
  }

  useEffect(() => {
    setBusy(actions.locked || selecting)
    return () => setBusy(false)
  }, [actions.locked, selecting, setBusy])

  useEffect(() => {
    const controller = new AbortController()
    const { signal } = controller
    setFailed(false)
    setSelecting(false)
    async function load() {
      const search = new URLSearchParams(query)
      search.set('page', String(page))
      search.set('page_size', String(pageSize))
      try {
        const response = await apiFetch(import.meta.env.BASE_URL + 'api/records?' + search, { signal })
        if (!response.ok) throw new Error()
        const result: PaginatedResponse<ApplyRecord> & {search_applied?: boolean} = await response.json()
        if (signal.aborted) return
        if (!Array.isArray(result?.records)) throw new Error()
        // During a rolling update an older service silently ignores q. Never
        // present an unfiltered list as search results or allow bulk actions on it.
        if (search.has('q') && result.search_applied !== true) {
          setUnsupported(true)
          return
        }
        // A task or another tab may have processed checked rows since the last visit.
        setSelected(previous => {
          if (!previous.size) return previous
          const next = new Map(previous)
          for (const row of result.records) {
            if (row.manual_only || row.status !== scope || recordPlatform(row.job_url) !== next.get(row.id)) next.delete(row.id)
          }
          return next
        })
        setData({ ...result, page })
      } catch {
        if (!signal.aborted) setFailed(true)
      }
    }
    void load()
    return () => {
      controller.abort()
      selectRequest.current?.abort()
    }
  }, [page, query, reload, scope])

  const lastPage = data && Math.max(1, data.total_pages)
  useEffect(() => {
    if (lastPage && page > lastPage) setPage(lastPage, true)
  }, [lastPage, page, setPage])

  // Newer records can push a dashboard link off the current page between clicks.
  // Use the detail endpoint only when the list cannot supply the requested row.
  const missingId = data && lastPage && page <= lastPage && recordId &&
    !data.records.some(row => row.id === recordId) ? recordId : 0
  const [extra, setExtra] = useState<ApplyRecord | null>(null)
  const [unavailable, setUnavailable] = useState(false)
  useEffect(() => {
    setExtra(null)
    setUnavailable(false)
    if (!missingId) return
    const controller = new AbortController()
    const { signal } = controller
    async function loadDetail() {
      try {
        const response = await apiFetch(import.meta.env.BASE_URL + 'api/records/' + missingId, { signal })
        if (!response.ok) throw new Error()
        const row: ApplyRecord = await response.json()
        if (row?.id !== missingId || (singleChannel && recordPlatform(row.job_url) !== 'liepin')) throw new Error()
        if (!signal.aborted) setExtra(row)
      } catch {
        if (!signal.aborted) setUnavailable(true)
      }
    }
    void loadDetail()
    return () => controller.abort()
  }, [missingId])

  function select(ids: number[]) {
    // Remember the channel for off-page selections without loading those pages again.
    const visible = new Map<number, Channel>(data?.records.map(row => [row.id, recordPlatform(row.job_url)]))
    actions.clearWarning()
    setSelected(new Map<number, Channel>(ids.map(id => [id, visible.get(id) ?? selected.get(id) ?? ''])))
  }

  async function selectAll() {
    if (!platform) {
      actions.warn('跨页全选前，请先在上方选择一个平台。')
      return
    }
    actions.clearWarning()
    const controller = new AbortController()
    selectRequest.current = controller
    const { signal } = controller
    const search = new URLSearchParams(query)
    search.delete('status')
    search.set('include_status', scope)
    setSelecting(true)
    try {
      const response = await apiFetch(import.meta.env.BASE_URL + 'api/records_retryable_ids?' + search, { signal })
      if (!response.ok) throw new Error()
      const data = await response.json()
      if (signal.aborted) return
      if (!Array.isArray(data?.record_ids) || (search.has('q') && data.search_applied !== true)) throw new Error()
      setSelected(new Map<number, Channel>(data.record_ids.map((id: number) => [id, platform])))
      if (!data.record_ids.length) actions.warn('没有可选记录，请刷新后查看最新状态。')
    } catch {
      if (!signal.aborted) actions.warn('加载可选记录失败，请重试。')
    } finally {
      if (!signal.aborted) setSelecting(false)
    }
  }

  const linked = extra?.id === missingId ? extra : undefined

  if (unsupported) return <div className="record-notice is-error" role="alert">
    <span>历史搜索暂不可用，请清空搜索后查看记录。</span>
  </div>

  return (
    <div ref={anchor}>
      {actions.feedback}
      {!!missingId && !linked && <div className={'record-notice ' + (unavailable ? 'is-error' : 'is-busy')}
        role={unavailable ? 'alert' : 'status'}>
        {unavailable ? '暂时无法打开这条记录，请刷新后重试。' : '正在打开投递详情…'}
        <button className="btn btn-ghost btn-sm" aria-label="关闭提示" onClick={close}><X size={16} /></button>
      </div>}
      {(failed || !data?.records.length) && (
        <RecordState loading={!failed && (!data || !!lastPage && page > lastPage)} failed={failed} refresh={refresh} reset={reset} />
      )}
      {data && (data.records.length > 0 || linked) && (
        <RecordTable onUpdate={row => setData(prev => prev && ({...prev,
          records:prev.records.map(item => item.id === row.id ? row : item)}))} rows={data.records} count={data.total} scope={scope} selected={[...selected.keys()]} onSelect={select}
          linkedDetail={linked}
          actions={actions} selectionChannels={selected} disabled={selecting || !!missingId && !linked && !unavailable}
          onSelectAll={data.total_pages > 1 && scope && platform ? selectAll : undefined}
          selectByPlatform={data.total_pages > 1 && !platform && !!status && !!scope}
          pagination={{ page, pages: data.total_pages, disabled: actions.locked || selecting,
            onPage: next => {
              setPage(next)
              anchor.current?.scrollIntoView({ block: 'start' })
            } }} />
      )}
    </div>
  )
}
