import { type ReactNode } from 'react'
import { Link } from 'react-router-dom'
import { ArrowRight, ChevronLeft, ChevronRight, Loader2, RefreshCw, Search } from 'lucide-react'
import { readOnly } from './RecordActions'
import './records.css'

export const pageSize = 15
export const singleChannel = import.meta.env.VITE_LIEPIN_ONLY === 'true'
export const platforms = { boss: 'BOSS 直聘', liepin: '猎聘' }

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
      <ellipse cx="80" cy="101" rx="54" ry="5" fill="#eef2ff" />
      <path d="M26 58a55 45 0 01109 2" stroke="#d9e2fe" strokeWidth="1.6" strokeDasharray="1 6" />
      <path d="M50 48 94 30a6 6 0 018 3l15 36-64 20-9-31Z" fill="#d6e2ff" stroke="#afc5fe" strokeWidth="1.4" />
      <g transform="rotate(-10 74 57)">
        <rect x="46" y="21" width="56" height="70" rx="7" fill="white" stroke="#95b0f1" strokeWidth="1.8" />
        <rect x="56" y="33" width="17" height="5" rx="2.5" fill="#7799ec" />
        <path d="M58 48h33M58 57h27M58 66h33" stroke="#d3e0fc" strokeWidth="3.5" />
      </g>
      <path d="M34 67a5 5 0 015-6h21l8 9h21l8-9h21a5 5 0 015 6l-5 26a7 7 0 01-7 6H46a7 7 0 01-7-6Z" fill="#b9cfff" stroke="#7a9eec" strokeWidth="1.6" />
      <path d="M39 68h18l8 9h27l8-9h17" stroke="#d9e6ff" strokeWidth="3" />
      <circle cx="116" cy="83" r="17" fill="#315be3" stroke="white" strokeWidth="3" />
      {review
        ? <path d="m109 83 5 5 9-10" stroke="white" strokeWidth="2.6" />
        : <path d="M116 75v8l5 3" stroke="white" strokeWidth="2.6" />}
      <path d="M120 18v10M115 23h10M21 65v6M18 68h6" stroke="#769cf1" strokeWidth="2" />
      <circle cx="135" cy="50" r="3" fill="#b9ccff" />
    </svg>
  )
}

export function RecordState({ loading, failed, refresh, review = false, reset }: {
  loading: boolean
  failed: boolean
  refresh: () => void
  review?: boolean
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
      <h2>{reset ? '没有符合条件的记录' : review ? '暂无待确认' : '暂无记录'}</h2>
      <p>{reset ? '试试其他条件，或清空筛选查看全部记录。' : review
        ? '开始任务后，需要你确认的事项会出现在这里。'
        : '开始任务后，可以在这里查看每条记录的处理结果。'}</p>
      {reset ? <button className="btn btn-secondary" onClick={reset}>清空筛选</button> :
        <Link to="/dashboard" className="btn btn-primary">返回工作台 <ArrowRight size={16} /></Link>}
    </div>
  )
}

export function Pagination({ page, pages, onPage, disabled }: {
  page: number
  pages: number
  onPage: (page: number) => void
  disabled: boolean
}) {
  if (pages <= 1) return null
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
