import { NavLink, Outlet, useLocation } from 'react-router-dom'
import { LayoutDashboard, History, Settings, Bot, ListChecks, Circle } from 'lucide-react'
import clsx from 'clsx'
import { useStats } from '../contexts/StatsContext'

const phaseLabelMap: Record<string, string> = {
  idle: '准备就绪',
  starting: '任务启动中',
  authenticating: '准备登录',
  waiting_login: '等待登录',
  searching: '搜索岗位中',
  review_pending: '等待人工确认',
  applying_approved: '投递已确认岗位',
  applying: '按队列投递中',
  paused: '任务已暂停',
  stopped: '任务已停止',
  completed: '任务已完成',
  running: '任务执行中',
}

function Layout() {
  const location = useLocation()
  const { stats } = useStats()

  const navItems = [
    { path: '/dashboard', label: '工作台', icon: LayoutDashboard },
    { path: '/review', label: '待确认', icon: ListChecks, badge: stats.pending_review_count },
    { path: '/history', label: '投递记录', icon: History },
    { path: '/config', label: '系统配置', icon: Settings },
  ]

  const phaseLabel = phaseLabelMap[stats.task_phase] || stats.task_message || '准备就绪'
  const platformLabel = stats.current_platform === 'boss' ? 'BOSS直聘' : '猎聘'
  const isBusy = stats.task_running || stats.waiting_for_login

  return (
    <div className="min-h-screen bg-[var(--bg-deep)]">
      <header className="sticky top-0 z-50 h-16 border-b border-[var(--border-default)] bg-[rgba(15,15,24,0.88)] backdrop-blur-xl">
        <div className="h-full px-4 sm:px-6 flex items-center justify-between max-w-[1600px] mx-auto gap-4">
          <div className="flex items-center gap-3 min-w-0">
            <div className="w-10 h-10 rounded-xl bg-[var(--accent-primary)] flex items-center justify-center shadow-[0_8px_24px_rgba(0,229,204,0.18)]">
              <Bot className="w-5 h-5 text-[var(--text-inverse)]" />
            </div>
            <div className="min-w-0 leading-tight">
              <h1 className="text-lg font-semibold text-[var(--text-primary)]">OfferClaw</h1>
              <p className="mt-0.5 text-[12px] text-[var(--text-tertiary)] truncate">求职投递工作台</p>
            </div>
          </div>

          <div className="hidden md:flex items-center gap-3">
            <div className="flex items-center gap-2 px-3 py-2 rounded-xl border border-[var(--border-default)] bg-[var(--bg-surface)]">
              <Circle
                className="w-2.5 h-2.5 fill-current"
                style={{ color: isBusy ? 'var(--accent-primary)' : 'var(--text-tertiary)' }}
              />
              <span className="text-[13px] text-[var(--text-secondary)]">{phaseLabel}</span>
            </div>
            <div className="px-3 py-2 rounded-xl bg-[var(--bg-surface)] border border-[var(--border-default)] text-[13px] text-[var(--text-secondary)]">
              {platformLabel}
            </div>
          </div>
        </div>
      </header>

      <div className="mx-auto max-w-[1600px] px-4 py-4 sm:px-6 lg:grid lg:grid-cols-[240px_minmax(0,1fr)] lg:gap-6 lg:py-6">
        <aside className="mb-4 lg:mb-0">
          <div className="lg:sticky lg:top-24">
            <div className="rounded-3xl border border-[var(--border-default)] bg-[var(--bg-base)]">
              <div className="hidden lg:block border-b border-[var(--border-default)] p-4">
                <div className="rounded-2xl bg-[var(--bg-surface)] border border-[var(--border-default)] p-4">
                  <div className="text-[12px] text-[var(--text-tertiary)]">当前阶段</div>
                  <div className="mt-1 text-[15px] font-semibold text-[var(--text-primary)]">{phaseLabel}</div>
                  <div className="mt-3 flex items-center justify-between text-[12px] text-[var(--text-secondary)]">
                    <span>本轮成功</span>
                    <span className="font-medium text-[var(--text-primary)]">{stats.current_session_success_count}</span>
                  </div>
                  <div className="mt-1 flex items-center justify-between text-[12px] text-[var(--text-secondary)]">
                    <span>待确认</span>
                    <span className="font-medium text-[var(--text-primary)]">{stats.pending_review_count}</span>
                  </div>
                </div>
              </div>

              <nav className="grid gap-2 p-3 md:grid-cols-2 lg:grid-cols-1">
                {navItems.map((item) => {
                  const Icon = item.icon
                  const isActive = location.pathname.startsWith(item.path)
                  return (
                    <NavLink
                      key={item.path}
                      to={item.path}
                      className={clsx(
                        'flex items-center justify-between gap-3 rounded-2xl px-3 py-3 text-sm transition-all',
                        isActive
                          ? 'bg-[var(--accent-primary-light)] text-[var(--accent-primary)] border border-[rgba(0,229,204,0.18)]'
                          : 'text-[var(--text-secondary)] hover:bg-[var(--bg-surface)] hover:text-[var(--text-primary)] border border-transparent'
                      )}
                    >
                      <span className="flex items-center gap-3 min-w-0">
                        <Icon className="w-4 h-4 flex-shrink-0" />
                        <span>{item.label}</span>
                      </span>
                      {typeof item.badge === 'number' && item.badge > 0 && (
                        <span className="px-2 py-0.5 rounded-full text-[11px] font-semibold bg-[var(--accent-primary)] text-[var(--text-inverse)]">
                          {item.badge}
                        </span>
                      )}
                    </NavLink>
                  )
                })}
              </nav>
            </div>
          </div>
        </aside>

        <main className="min-w-0 bg-[linear-gradient(180deg,rgba(11,11,18,0.98)_0%,rgba(8,8,16,1)_100%)]">
          <div className="max-w-[1400px]">
            <Outlet />
          </div>
        </main>
      </div>
    </div>
  )
}

export default Layout
