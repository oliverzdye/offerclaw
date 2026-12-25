import { Link } from 'react-router-dom'
import { ArrowRight, LayoutDashboard } from 'lucide-react'
import { useStats } from '../contexts/StatsContext'
import ReviewQueuePanel from '../components/ReviewQueuePanel'

export default function Review() {
  const { stats } = useStats()

  return (
    <div className="space-y-6 animate-fade-in">
      <div className="flex flex-col gap-5 lg:flex-row lg:items-start lg:justify-between">
        <div>
          <h1
            className="text-[22px] font-semibold text-[var(--text-primary)]"
            style={{ fontFamily: 'var(--font-display)' }}
          >
            待确认
          </h1>
        </div>

        <div className="grid gap-3 sm:grid-cols-[140px_220px]">
          <div className="flex min-h-[88px] flex-col justify-center rounded-2xl border border-[var(--border-default)] bg-[var(--bg-surface)] px-4 py-3">
            <div className="text-[12px] text-[var(--text-tertiary)]">剩余待确认</div>
            <div className="mt-1 text-[20px] font-semibold text-[var(--text-primary)]">{stats.pending_review_count}</div>
          </div>
          <Link to="/dashboard" className="btn btn-secondary min-h-[88px] justify-center rounded-2xl px-6">
            <LayoutDashboard className="w-4 h-4" />
            返回工作台
          </Link>
        </div>
      </div>

      <div className="flex justify-end">
        <Link to="/history" className="inline-flex shrink-0 items-center gap-2 text-[13px] font-medium text-[var(--accent-primary)]">
          查看历史记录
          <ArrowRight className="w-4 h-4" />
        </Link>
      </div>

      <ReviewQueuePanel />
    </div>
  )
}
