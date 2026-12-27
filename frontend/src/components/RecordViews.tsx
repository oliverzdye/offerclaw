import { useEffect, useRef, useState, type ReactNode } from 'react'
import { Link, useLocation, useNavigate, useNavigationType, useSearchParams } from 'react-router-dom'
import { ArrowRight, ChevronLeft, ChevronRight, Loader2, RefreshCw, Search, X } from 'lucide-react'
import Choice from './Choice'
import { readOnly } from './RecordActions'
import { platforms } from '../platforms'
import './records.css'

export const pageSize = 15
export const singleChannel = import.meta.env.VITE_LIEPIN_ONLY === 'true'

function positive(value: string | null) {
  return value && /^[1-9]\d*$/.test(value) && Number.isSafeInteger(+value) ? +value : 0
}

// Only the list that was used to open a dialog is a safe Back target.
// A link from the dashboard (or a bookmark) closes onto its own list.
export function useRecordRoute(returnPage?: number) {
  const [params, setParams] = useSearchParams()
  const { state } = useLocation()
  const navigate = useNavigate()
  const page = positive(params.get('page')) || 1
  const recordId = positive(params.get('record'))
  const search = typeof state?.recordSearch === 'string' ? state.recordSearch : ''

  function change(values: Record<string, string>, replace = false, nextState = state) {
    const next = new URLSearchParams(params)
    for (const [key, value] of Object.entries(values)) {
      if (value) next.set(key, value)
      else next.delete(key)
    }
    if (next.toString() !== params.toString() || state !== nextState) {
      setParams(next, { replace, state: nextState })
    }
  }

  return {
    params, page, recordId, search,
    replace: (values: Record<string, string>) => change(values, true),
    setPage: (value: number, replace = false) => change({ page: value > 1 ? String(value) : '' }, replace),
    open: (id: number) => change({ record: String(id) }, false, { ...state, fromRecordList: true }),
    close: () => state?.fromRecordList ? navigate(-1) : change({
      record: '', ...(returnPage && { page: returnPage > 1 ? String(returnPage) : '' }),
    }, true),
    // Keep free text out of URLs and preserve it on browser Back.
    filter: (values: Record<string, string>, text = search) => change(
      { ...values, page: '', record: '' }, text !== search, { recordSearch: text },
    ),
  }
}

export function useRecordFilters() {
  const route = useRecordRoute()
  const navigation = useNavigationType()
  const [search, setSearch] = useState(route.search)
  // The router defers navigation. Keep typing synchronous, including IME composition.
  useEffect(() => {
    if (navigation !== 'REPLACE') setSearch(route.search)
  }, [navigation, route.search])
  return {
    ...route, search, filtering: search !== route.search,
    filter(values: Record<string, string>, text = search) {
      setSearch(text)
      route.filter(values, text)
    },
  }
}

export function RecordSearch({ value, onChange, disabled }: {
  value: string
  onChange: (value: string) => void
  disabled: boolean
}) {
  const input = useRef<HTMLInputElement>(null)
  return (
    <div className="record-search">
      <Search size={17} />
      <input ref={input} className="input" aria-label="搜索职位、公司或地点" placeholder="职位、公司或地点"
        disabled={disabled} value={value} onChange={e => onChange(e.target.value)} />
      {value && <button className="icon-button" disabled={disabled} aria-label="清空搜索"
        onClick={() => { onChange(''); input.current?.focus() }}><X size={16} /></button>}
    </div>
  )
}

export function RecordPage({ review, children }: { review?: boolean; children: ReactNode }) {
  return (
    <div className="record-page">
      <div className="record-heading">
        <h1>{review ? '待确认' : '历史记录'}</h1>
        <Link className="record-link" to={review ? '/history' : '/review'}>
          {review ? '查看历史记录' : '查看待确认'} <ArrowRight size={16} />
        </Link>
      </div>
      {readOnly && <p className="record-readonly">这里仅支持查看，请在本地工作台处理记录。</p>}
      {children}
    </div>
  )
}

export function PlatformFilter({ value, onChange, disabled }: {
  value: string
  onChange: (value: string) => void
  disabled: boolean
}) {
  if (singleChannel) return null
  return (
    <div className="record-platforms" role="group" aria-label="筛选平台">
      {Object.entries({ '': '全部平台', ...platforms }).map(([key, name]) => (
        <button key={key} type="button" aria-pressed={value === key}
          onClick={() => onChange(key)} disabled={disabled}>{name}</button>
      ))}
    </div>
  )
}

function EmptyArt({ review }: { review: boolean }) {
  return (
    <svg aria-hidden="true" width="160" height="116" viewBox="0 0 160 116" fill="none" strokeLinecap="round" strokeLinejoin="round">
      <ellipse cx="80" cy="101" rx="54" ry="5" fill="var(--bg-base)" />
      <path d="M26 58a55 45 0 01109 2" stroke="var(--border-strong)" strokeWidth="1.6" strokeDasharray="1 6" />
      <path d="M50 48 94 30a6 6 0 018 3l15 36-64 20-9-31Z" fill="var(--accent-primary-light)" stroke="var(--accent-border)" strokeWidth="1.4" />
      <g transform="rotate(-10 74 57)">
        <rect x="46" y="21" width="56" height="70" rx="7" fill="var(--bg-elevated)" stroke="var(--accent-primary)" strokeWidth="1.8" />
        <rect x="56" y="33" width="17" height="5" rx="2.5" fill="var(--accent-primary)" />
        <path d="M58 48h33M58 57h27M58 66h33" stroke="var(--border-strong)" strokeWidth="3.5" />
      </g>
      <path d="M34 67a5 5 0 015-6h21l8 9h21l8-9h21a5 5 0 015 6l-5 26a7 7 0 01-7 6H46a7 7 0 01-7-6Z" fill="#163d40" stroke="#248c87" strokeWidth="1.6" />
      <path d="M39 68h18l8 9h27l8-9h17" stroke="#1e5d60" strokeWidth="3" />
      <circle cx="116" cy="83" r="17" fill="var(--accent-primary)" stroke="var(--bg-deep)" strokeWidth="3" />
      {review
        ? <path d="m109 83 5 5 9-10" stroke="var(--bg-deep)" strokeWidth="2.6" />
        : <path d="M116 75v8l5 3" stroke="var(--bg-deep)" strokeWidth="2.6" />}
      <path d="M120 18v10M115 23h10M21 65v6M18 68h6" stroke="var(--accent-primary)" strokeWidth="2" />
      <circle cx="135" cy="50" r="3" fill="var(--accent-primary)" />
    </svg>
  )
}

export function RecordState({ loading, failed, refresh, review = false, currentOnly = false, reset }: {
  loading: boolean
  failed: boolean
  refresh: () => void
  review?: boolean
  currentOnly?: boolean
  reset?: () => void
}) {
  if (loading) return <div className="record-empty" role="status"><Loader2 size={26} className="animate-spin" />正在加载…</div>
  if (failed) return (
    <div className="record-empty" role="alert">
      <p>{review ? '待确认列表' : '记录'}加载失败，请检查网络后重试。</p>
      <button className="btn btn-secondary" onClick={refresh}><RefreshCw size={16} />重新加载</button>
    </div>
  )
  return (
    <div className="record-empty">
      {reset ? <Search size={36} strokeWidth={1.6} /> : <EmptyArt review={review} />}
      <h2>{reset ? '没有符合条件的记录' : currentOnly ? '本轮暂无待确认岗位' : review ? '暂无待确认' : '暂无记录'}</h2>
      <p>{reset ? '试试其他条件，或清空筛选查看全部记录。' : currentOnly ? '切换到「全部待确认」可查看之前的岗位。' : review
        ? '开始任务后，需要你确认的事项会出现在这里。'
        : '开始任务后，可以在这里查看每条记录的处理结果。'}</p>
      {reset ? <button className="btn btn-secondary" onClick={reset}>清空筛选</button> : currentOnly ?
        <Link to="/review" className="btn btn-primary">查看全部待确认 <ArrowRight size={16} /></Link> :
        <Link to="/dashboard" className="btn btn-primary">返回工作台 <ArrowRight size={16} /></Link>}
    </div>
  )
}

export type PaginationProps = {
  page: number
  pages: number
  onPage: (page: number) => void
  disabled: boolean
}

export function Pagination({ page, pages, onPage, disabled, jump }: PaginationProps & { jump?: boolean }) {
  if (pages <= 1) return null
  if (jump) return (
    <Choice label="跳转页码" triggerLabel={'第 ' + page + ' / ' + pages + ' 页'}
      value={String(page)} disabled={disabled} onChange={value => onPage(Number(value))}
      options={Array.from({ length: pages }, (_, i) => ({ value: String(i + 1), label: '第 ' + (i + 1) + ' 页' }))} />
  )
  return (
    <div className="record-pages">
      第 {page} / {pages} 页
      <button aria-label="上一页" className="btn btn-secondary btn-sm" onClick={() => onPage(page - 1)} disabled={disabled || page <= 1}>
        <ChevronLeft size={16} />
      </button>
      <button aria-label="下一页" className="btn btn-secondary btn-sm" onClick={() => onPage(page + 1)} disabled={disabled || page >= pages}>
        <ChevronRight size={16} />
      </button>
    </div>
  )
}
