import { Link } from 'react-router-dom'
import { ListChecks, ArrowRight, LayoutDashboard } from 'lucide-react'
import { useStats } from '../contexts/StatsContext'
import ReviewQueuePanel from '../components/ReviewQueuePanel'

export default function Review() {
  const { stats } = useStats()

  return (
    <div className="space-y-6 animate-fade-in">
      <div className="flex flex-col gap-5 lg:flex-row lg:items-start lg:justify-between">
        <div>
          <div className="inline-flex items-center gap-2 rounded-full border border-[var(--border-default)] bg-[var(--bg-surface)] px-3 py-1.5 text-[12px] text-[var(--text-tertiary)]">
            <ListChecks className="w-3.5 h-3.5" />
            人工筛选中心
          </div>
          <h1
            className="mt-3 text-[22px] font-semibold text-[var(--text-primary)]"
            style={{ fontFamily: 'var(--font-display)' }}
          >
            待确认
          </h1>
          <p className="mt-1 text-[13px] text-[var(--text-tertiary)]">
            搜索阶段和投递阶段已经拆开。这里专门负责看候选、做判断、触发自动续跑。
          </p>
        </div>

        <div className="grid gap-3 sm:grid-cols-[140px_220px]">
          <div className="flex min-h-[88px] flex-col justify-center rounded-2xl border border-[var(--border-default)] bg-[var(--bg-surface)] px-4 py-3">
            <div className="text-[12px] text-[var(--text-tertiary)]">当前待确认</div>
            <div className="mt-1 text-[20px] font-semibold text-[var(--text-primary)]">{stats.pending_review_count}</div>
          </div>
          <Link to="/dashboard" className="btn btn-secondary min-h-[88px] justify-center rounded-2xl px-6">
            <LayoutDashboard className="w-4 h-4" />
            返回工作台
          </Link>
        </div>
      </div>

      <div className="rounded-3xl border border-[var(--border-default)] bg-[linear-gradient(135deg,rgba(0,229,204,0.08),rgba(255,255,255,0.02))] p-5">
        <div className="flex flex-col gap-3 lg:flex-row lg:items-center lg:justify-between">
          <div>
            <div className="text-[14px] font-medium text-[var(--text-primary)]">当前流程</div>
            <div className="mt-1 max-w-3xl text-[13px] leading-6 text-[var(--text-tertiary)]">
              搜索结果先进入这里，批量通过后系统自动继续投递，避免“又要确认、又要回去启动”的来回跳转。
            </div>
          </div>
          <Link to="/history" className="inline-flex shrink-0 items-center gap-2 self-start text-[13px] font-medium text-[var(--accent-primary)] lg:self-center">
            查看投递记录
            <ArrowRight className="w-4 h-4" />
          </Link>
        </div>
      </div>

      <ReviewQueuePanel />
    </div>
  )
}
