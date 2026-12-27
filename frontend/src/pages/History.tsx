import { apiFetch } from '../apiFetch'
import { useEffect, useRef, useState } from 'react'
import { useSearchParams } from 'react-router-dom'
import { RefreshCw, X } from 'lucide-react'
import Choice from '../components/Choice'
import { platformKey, platforms } from '../platforms'
import RecordDate, { validDate } from '../components/RecordDate'
import RecordTable, { statuses } from '../components/RecordTable'
import { recordPlatform, useRecordActions } from '../components/RecordActions'
import { pageSize, Pagination, PlatformFilter, RecordPage, RecordState, singleChannel, useRecordRoute } from '../components/RecordViews'
import type { ApplyRecord, PaginatedResponse } from '../types'

const statusChoices = [
  { value: '', label: '全部状态' },
  { value: 'outcomes', label: '投递结果' },
  ...Object.entries(statuses).map(([value, label]) => ({ value, label })),
]

export default function History() {
  const [params, setParams] = useSearchParams()
  const [busy, setBusy] = useState(false)
  const [reload, setReload] = useState(0)
  const status = statusChoices.find(choice => choice.value === params.get('status'))?.value || ''
  const routePlatform = platformKey(params.get('platform'))
  const platform = singleChannel ? 'liepin' : routePlatform
  useEffect(() => {
    if (!routePlatform || params.get('platform') === platforms[routePlatform]) return
    const next = new URLSearchParams(params)
    next.set('platform', platforms[routePlatform])
    setParams(next, { replace: true })
  }, [params, routePlatform, setParams])
  const date = validDate(params.get('date') || '')
  const filters = new URLSearchParams()
  if (status) filters.set('status', status)
  if (platform) filters.set('platform', platform)
  if (date) filters.set('date', date)
  const query = filters.toString()
  const reset = status || date || (!singleChannel && platform) ? () => setParams({}) : undefined

  function change(key: string, value: string) {
    if ((filters.get(key) || '') === value) return
    const next = new URLSearchParams(filters)
    if (value) next.set(key, value)
    else next.delete(key)
    const selected = platformKey(next.get('platform'))
    if (selected) next.set('platform', platforms[selected])
    if (next.toString() !== params.toString()) setParams(next)
  }

  return (
    <RecordPage>
      <div className="card record-panel">
        <div className={'record-filters is-history' + (singleChannel ? ' is-single' : '')}>
          <Choice label="投递状态" value={status} options={statusChoices} disabled={busy}
            onChange={value => change('status', value)} />
          <RecordDate value={date} disabled={busy} onChange={value => change('date', value)} />
          <PlatformFilter value={platform} disabled={busy} onChange={value => change('platform', value)} />
          {reset && <button className="record-link" disabled={busy} onClick={reset}>重置</button>}
          <button className="btn btn-secondary icon-button" aria-label="刷新" title="刷新" disabled={busy}
            onClick={() => setReload(n => n + 1)}><RefreshCw size={16} /></button>
        </div>
        {status === 'outcomes' && <div className="record-outcomes">
          <span>仅显示成功、失败、模拟和待核实的记录。</span>
          <button className="record-link" disabled={busy} onClick={() => change('status', '')}>
            {date ? '查看当天全部状态' : '查看全部状态'}
          </button>
        </div>}
        {/* Keep selection across pages but never across a different result set, including browser navigation. */}
        <HistoryList key={query + ':' + reload} query={query} reset={reset} setBusy={setBusy} />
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
  const platform = params.get('platform')
  const scope = status === 'approved' ? 'approved' : !status || status === 'failed' ? 'failed' : ''
  const [reload, setReload] = useState(0)
  const [result, setData] = useState<PaginatedResponse<ApplyRecord> | null>(null)
  const data = result?.page === page ? result : null
  const [failed, setFailed] = useState(false)
  const [selected, setSelected] = useState<number[]>([])
  const [selectionPlatform, setSelectionPlatform] = useState('')
  const [selecting, setSelecting] = useState(false)
  const anchor = useRef<HTMLDivElement>(null)
  const selectRequest = useRef<AbortController>()
  const actions = useRecordActions(refresh, platform || undefined)

  function refresh() {
    setSelected([])
    setFailed(false)
    setData(null)
    setReload(n => n + 1)
  }

  useEffect(() => {
    setBusy(actions.locked || selecting)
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
        const result: PaginatedResponse<ApplyRecord> = await response.json()
        if (signal.aborted) return
        if (!Array.isArray(result?.records)) throw new Error()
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
  }, [page, query, reload])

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
    const current = new Set(ids)
    const channels = new Set<string>(data?.records.filter(row => current.has(row.id)).map(row => recordPlatform(row.job_url)))
    if (selected.some(id => current.has(id))) channels.add(selectionPlatform)
    if (channels.size > 1) {
      actions.warn('请选择同一平台的职位，或先按平台筛选再批量投递。')
      return
    }
    actions.clearWarning()
    setSelectionPlatform(platform || [...channels][0] || '')
    setSelected(ids)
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
      if (!Array.isArray(data?.record_ids)) throw new Error()
      setSelectionPlatform(platform)
      setSelected(data.record_ids)
      if (!data.record_ids.length) actions.warn('没有可选记录，请刷新后查看最新状态。')
    } catch {
      if (!signal.aborted) actions.warn('加载可选记录失败，请重试。')
    } finally {
      if (!signal.aborted) setSelecting(false)
    }
  }

  const linked = extra?.id === missingId ? extra : undefined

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
          records:prev.records.map(item => item.id === row.id ? row : item)}))} rows={data.records} count={data.total} scope={scope} selected={selected} onSelect={select}
          linkedDetail={linked}
          actions={actions} selectionPlatform={selectionPlatform} disabled={selecting || !!missingId && !linked && !unavailable}
          onSelectAll={data.total_pages > 1 && scope && platform ? selectAll : undefined}
          selectByPlatform={data.total_pages > 1 && !platform && !!status && !!scope}
          pages={<Pagination page={page} pages={data.total_pages} disabled={actions.locked || selecting}
            onPage={next => {
              setPage(next)
              anchor.current?.scrollIntoView({ block: 'start' })
            }} />} />
      )}
    </div>
  )
}
