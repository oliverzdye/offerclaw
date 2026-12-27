import { apiFetch } from '../apiFetch'
import { useEffect, useMemo, useRef, useState } from 'react'
import { Link, useNavigationType, useSearchParams } from 'react-router-dom'
import { RefreshCw, Search, X } from 'lucide-react'
import { useStats } from '../contexts/StatsContext'
import { platformKey, platforms } from '../platforms'
import type { ReviewRecord } from '../types'
import Choice from './Choice'
import RecordTable from './RecordTable'
import { readOnly, recordPlatform, useRecordActions } from './RecordActions'
import { pageSize, Pagination, PlatformFilter, RecordState, singleChannel, useRecordRoute } from './RecordViews'

export default function ReviewQueuePanel() {
  const [params, setParams] = useSearchParams()
  const { stats, available } = useStats()
  const currentOnly = !singleChannel && !readOnly && params.get('scope') === 'current'
  const latest = stats.latest_pending_review_count
  return <>
    {!singleChannel && !readOnly && (currentOnly || latest != null) &&
      <div className="record-batches record-platforms" role="group" aria-label="筛选批次">
        <button aria-pressed={!currentOnly} onClick={() => currentOnly && setParams({})}>全部待确认{available && ' · ' + stats.pending_review_count}</button>
        <button aria-pressed={currentOnly} onClick={() => !currentOnly && setParams({scope:'current'})}>
          本轮待确认{latest != null && ' · ' + latest}
        </button>
      </div>}
    {/* Scope changes, including browser Back, must discard the previous batch's selection. */}
    <PendingList key={currentOnly ? 'current' : 'all'} currentOnly={currentOnly} />
  </>
}

function PendingList({ currentOnly }: { currentOnly: boolean }) {
  const panel = useRef<HTMLDivElement>(null)
  const { params, page, setPage, search: savedSearch, filter, recordId, close } = useRecordRoute()
  const navigation = useNavigationType()
  const [search, setSearch] = useState(savedSearch)
  // The router defers navigation. Keep typing synchronous, including IME composition.
  useEffect(() => {
    if (navigation === 'POP') setSearch(savedSearch)
  }, [navigation, savedSearch])
  const platform = singleChannel ? '' : platformKey(params.get('platform'))
  const order = params.get('order') === 'recent' ? 'recent' : 'score'
  const [records, setRecords] = useState<ReviewRecord[]>([])
  const [selected, setSelected] = useState<number[]>([])
  const [loading, setLoading] = useState(true)
  const [failed, setFailed] = useState(false)
  const [reload, setReload] = useState(0)
  const lastUpdate = useRef(0)
  const filtered = !!(search.trim() || platform)
  const actions = useRecordActions(ids => {
    const processed = new Set(ids)
    const remaining = selected.filter(id => !processed.has(id))
    if (!remaining.length) return refresh()
    setSelected(prev => prev.filter(id => !processed.has(id)))
    setRecords(prev => prev.filter(row => !processed.has(row.id)))
  })

  // Retain selection across pagination, never across a filter change, even with Back.
  useEffect(() => { setSelected([]) }, [search, platform, order])

  function refresh() {
    setSelected([])
    lastUpdate.current = 0
    setLoading(true)
    setReload(n => n + 1)
  }

  // Polling must not evict an open detail or a draft while the user is reviewing it.
  const paused = !!selected.length || actions.locked || (!!recordId && !loading && !failed)
  useEffect(() => {
    if (paused) return
    const controller = new AbortController()
    const { signal } = controller
    let timer: number
    async function update() {
      try {
        const url = import.meta.env.BASE_URL + 'api/review/pending' + (currentOnly ? '?scope=current' : '')
        const response = await apiFetch(url, { signal, cache: 'no-store' })
        if (!response.ok) throw new Error()
        const data = await response.json()
        if (!Array.isArray(data?.records)) throw new Error()
        if (signal.aborted) return
        lastUpdate.current = Date.now()
        setRecords(data.records)
        setFailed(false)
      } catch {
        if (!signal.aborted) setFailed(true)
      } finally {
        if (!signal.aborted) {
          setLoading(false)
          timer = window.setTimeout(update, 5000)
        }
      }
    }
    const delay = lastUpdate.current + 5000 - Date.now()
    if (delay > 0) timer = window.setTimeout(update, delay)
    else void update()
    return () => {
      controller.abort()
      window.clearTimeout(timer)
    }
  }, [paused, reload, currentOnly])

  const results = useMemo(() => {
    const query = search.trim().toLowerCase()
    const matches = records.filter(row =>
      (singleChannel ? recordPlatform(row.job_url) !== 'boss' : !platform || recordPlatform(row.job_url) === platform) &&
      (!query || [row.job_title, row.company, row.location].join(' ').toLowerCase().includes(query)))
    if (order === 'recent') matches.sort((a, b) => (b.applied_at || '').localeCompare(a.applied_at || '') || b.id - a.id)
    return matches
  }, [records, search, platform, order])
  const pageCount = Math.max(1, Math.ceil(results.length / pageSize))
  const index = recordId ? results.findIndex(row => row.id === recordId) : -1
  const current = index >= 0 ? Math.floor(index / pageSize) + 1 : Math.min(page, pageCount)
  useEffect(() => {
    if (!loading && !failed && page !== current) setPage(current, true)
  }, [loading, failed, page, current, setPage])
  const rows = results.slice((current - 1) * pageSize, current * pageSize)
  const batchRows = results.filter(row => !row.manual_only)

  function select(ids: number[]) {
    actions.clearWarning()
    setSelected(ids)
  }

  function reset() {
    actions.clearWarning()
    setSearch('')
    filter({ platform: '' }, '')
  }

  function updateSearch(value: string) {
    setSearch(value)
    filter({}, value)
  }

  return (
    <div ref={panel} className="card record-panel">
      {actions.feedback}
      {!!recordId && !loading && !failed && index < 0 && <div className="record-notice is-error" role="alert">
        <div>这条记录已不在当前列表。
          <Link to={'/history?record=' + recordId}>查看最新状态</Link>
        </div>
        <button className="btn btn-ghost btn-sm" aria-label="关闭提示" onClick={close}><X size={16} /></button>
      </div>}
      {(records.length > 0 || filtered) && (
        <div className={'record-filters' + (singleChannel ? ' is-single' : '')}>
          <div className="record-search">
            <Search size={17} />
            <input className="input" aria-label="搜索职位、公司或地点" placeholder="职位、公司或地点"
              disabled={actions.locked} value={search} onChange={e => updateSearch(e.target.value)} />
            {search && <button className="icon-button" disabled={actions.locked} aria-label="清空搜索"
              onClick={() => updateSearch('')}><X size={16} /></button>}
          </div>
          <PlatformFilter value={platform} disabled={actions.locked} onChange={value => {
            const key = platformKey(value)
            if (key !== platform) filter({ platform: key ? platforms[key] : '' })
          }} />
          <div className="record-sort">
            <Choice label="排序方式" value={order} disabled={actions.locked}
              options={[{ value: 'score', label: '匹配分优先' }, { value: 'recent', label: '最新优先' }]}
              onChange={value => filter({ order: value === 'recent' ? value : '' })} />
          </div>
          <button className="btn btn-secondary icon-button" aria-label="刷新" title="刷新"
            onClick={() => { actions.clearWarning(); refresh() }} disabled={actions.locked || loading}><RefreshCw size={16} /></button>
        </div>
      )}
      {loading || failed || !rows.length ? (
        <RecordState review currentOnly={currentOnly} loading={loading} failed={failed} refresh={refresh} reset={filtered ? reset : undefined} />
      ) : (
        <RecordTable onUpdate={row => setRecords(prev => prev.map(item => item.id === row.id ? row : item)
          .sort((a,b) => (b.score || 0) - (a.score || 0)))} rows={rows} count={results.length} scope="pending" selected={selected} onSelect={select}
          actions={actions} allRows={results} disabled={false}
          onSelectAll={pageCount > 1 && batchRows.length ? () => select(batchRows.map(row => row.id)) : undefined}
          pages={<Pagination page={current} pages={pageCount} disabled={actions.locked}
            onPage={next => { setPage(next); panel.current?.scrollIntoView({ block: 'start' }) }} />} />
      )}
    </div>
  )
}
