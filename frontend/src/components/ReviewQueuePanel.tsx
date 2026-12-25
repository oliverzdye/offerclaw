import { useEffect, useMemo, useRef, useState } from 'react'
import { RefreshCw, Search, X } from 'lucide-react'
import type { ReviewRecord } from '../types'
import Choice from './Choice'
import RecordTable from './RecordTable'
import { recordPlatform, useRecordActions } from './RecordActions'
import { pageSize, Pagination, PlatformFilter, RecordState, singleChannel } from './RecordViews'

export default function ReviewQueuePanel() {
  const panel = useRef<HTMLDivElement>(null)
  const [records, setRecords] = useState<ReviewRecord[]>([])
  const [selected, setSelected] = useState<number[]>([])
  const [loading, setLoading] = useState(true)
  const [failed, setFailed] = useState(false)
  const [reload, setReload] = useState(0)
  const [page, setPage] = useState(1)
  const [search, setSearch] = useState('')
  const [platform, setPlatform] = useState('')
  const [order, setOrder] = useState('score')
  const filtered = !!(search.trim() || platform)
  const actions = useRecordActions(() => refresh())

  function refresh() {
    setSelected([])
    setLoading(true)
    setReload(n => n + 1)
  }

  // Never reshuffle rows under an active selection or an open decision dialog.
  const paused = !!selected.length || actions.locked
  useEffect(() => {
    if (paused) return
    const controller = new AbortController()
    const { signal } = controller
    let timer: number
    async function update() {
      try {
        const response = await fetch(import.meta.env.BASE_URL + 'api/review/pending', { signal })
        if (!response.ok) throw new Error()
        const data = await response.json()
        if (!Array.isArray(data?.records)) throw new Error()
        if (signal.aborted) return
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
    void update()
    return () => {
      controller.abort()
      window.clearTimeout(timer)
    }
  }, [paused, reload])

  const results = useMemo(() => {
    const query = search.trim().toLowerCase()
    const matches = records.filter(row =>
      (singleChannel ? recordPlatform(row.job_url) !== 'boss' : !platform || recordPlatform(row.job_url) === platform) &&
      (!query || [row.job_title, row.company, row.location].join(' ').toLowerCase().includes(query)))
    if (order === 'recent') matches.sort((a, b) => b.applied_at.localeCompare(a.applied_at) || b.id - a.id)
    return matches
  }, [records, search, platform, order])
  const pageCount = Math.max(1, Math.ceil(results.length / pageSize))
  const current = Math.min(page, pageCount)
  const rows = results.slice((current - 1) * pageSize, current * pageSize)

  function select(ids: number[]) {
    actions.clearWarning()
    setSelected(ids)
  }

  function clearPage() {
    select([])
    setPage(1)
  }

  function reset() {
    setSearch('')
    setPlatform('')
    clearPage()
  }

  return (
    <div ref={panel} className="card record-panel">
      {actions.feedback}
      {(records.length > 0 || filtered) && (
        <div className={'record-filters' + (singleChannel ? ' is-single' : '')}>
          <div className="record-search">
            <Search size={17} />
            <input className="input" aria-label="搜索职位、公司或地点" placeholder="搜索职位、公司或地点"
              disabled={actions.locked} value={search} onChange={e => { setSearch(e.target.value); clearPage() }} />
            {search && <button className="icon-button" disabled={actions.locked} aria-label="清空搜索"
              onClick={() => { setSearch(''); clearPage() }}><X size={16} /></button>}
          </div>
          <PlatformFilter value={platform} disabled={actions.locked} onChange={value => { setPlatform(value); clearPage() }} />
          <div className="record-sort">
            <Choice label="排序方式" value={order} disabled={actions.locked}
              options={[{ value: 'score', label: '匹配分优先' }, { value: 'recent', label: '最新优先' }]}
              onChange={value => { setOrder(value); clearPage() }} />
          </div>
          <button className="btn btn-secondary icon-button" aria-label="刷新" title="刷新"
            onClick={() => { actions.clearWarning(); refresh() }} disabled={actions.locked || loading}><RefreshCw size={16} /></button>
        </div>
      )}
      {loading || failed || !rows.length ? (
        <RecordState review loading={loading} failed={failed} refresh={refresh} reset={filtered ? reset : undefined} />
      ) : (
        <RecordTable onUpdate={row => setRecords(prev => prev.map(item => item.id === row.id ? row : item)
          .sort((a,b) => (b.score || 0) - (a.score || 0)))} rows={rows} count={results.length} scope="pending" selected={selected} onSelect={select}
          actions={actions} allRows={results} disabled={false}
          onSelectAll={pageCount > 1 ? () => select(results.map(row => row.id)) : undefined}
          pages={<Pagination page={current} pages={pageCount} disabled={actions.locked}
            onPage={next => { setPage(next); panel.current?.scrollIntoView({ block: 'start' }) }} />} />
      )}
    </div>
  )
}
