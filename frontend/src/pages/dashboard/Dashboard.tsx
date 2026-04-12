import { useEffect, useMemo, useRef, useState } from 'react'
import { Link } from 'react-router-dom'
import {
  Play,
  Pause,
  Square,
  RotateCcw,
  AlertCircle,
  LogIn,
  CheckCircle,
  Circle,
  ArrowRight,
  Search,
  ListChecks,
  History,
  Settings,
} from 'lucide-react'
import clsx from 'clsx'
import { useStats } from '../../contexts/StatsContext'
import { useWebSocket } from '../../hooks/useWebSocket'
import { JobPreset, TaskConfig } from '../../types'

const phaseTitleMap: Record<string, string> = {
  idle: '准备就绪',
  starting: '任务启动中',
  authenticating: '准备登录',
  waiting_login: '等待你登录',
  searching: '正在搜索职位',
  review_pending: '等待人工确认',
  applying_approved: '正在投递已确认岗位',
  applying: '正在自动投递',
  paused: '任务已暂停',
  stopped: '任务已停止',
  completed: '任务已完成',
  running: '任务执行中',
}

const phaseHintMap: Record<string, string> = {
  idle: '可以直接开始新一轮搜索任务，参数从系统配置自动读取。',
  starting: '浏览器和任务上下文正在初始化，通常会在几十秒内进入下一阶段。',
  authenticating: '系统正在打开目标平台并准备检查登录态。',
  waiting_login: '你只需要在浏览器里完成登录或验证码，点“已登录，继续”即可。',
  searching: '正在抓取职位并生成候选列表，完成后会进入“待确认”。',
  review_pending: '候选岗位已经生成，接下来去“待确认”页做筛选。',
  applying_approved: '这轮任务正在消费你已经确认通过的岗位，不会重新搜索。',
  applying: '系统正在顺序执行投递动作，可以在右侧日志里看实时进展。',
  paused: '任务保留现场，恢复后会从当前流程继续。',
  stopped: '任务已经停止，浏览器和当前流程不会继续推进。',
  completed: '这一轮已经跑完，可以检查投递记录或继续发起新任务。',
  running: '任务正在推进中，具体步骤请看实时日志。',
}

export default function Dashboard() {
  const { stats, setStats, refreshStats } = useStats()
  const { logs, connected, clearLogs, waitingForLogin, setWaitingForLogin } = useWebSocket((newStats) => {
    setStats(newStats)
  })
  const [taskMessage, setTaskMessage] = useState('')
  const [taskError, setTaskError] = useState('')
  const [jobPresets, setJobPresets] = useState<JobPreset[]>([])
  const logContainerRef = useRef<HTMLDivElement>(null)

  const [taskConfig, setTaskConfig] = useState<TaskConfig>({
    keywords: 'AI产品经理',
    job_preset_id: '',
    city: '北京',
    daily_limit: 0,
    dry_run: false,
    min_score: 55,
    salary_min: 0,
    salary_max: 0,
    platform: 'liepin',
    run_approved_only: false,
    max_pages: 5,
  })

  const parseNonNegativeInt = (value: unknown, fallback = 0) => {
    const num = Number(value)
    if (!Number.isFinite(num)) return fallback
    return Math.max(0, Math.trunc(num))
  }

  const normalizePlatform = (value: unknown): TaskConfig['platform'] => {
    const v = String(value || '').trim().toLowerCase()
    if (v === 'boss') return 'boss'
    return 'liepin'
  }

  const pickCityName = (search: Record<string, unknown>, fallback: string) => {
    const cityName = String(search.city_name || '').trim()
    if (cityName) return cityName
    const city = String(search.city || '').trim()
    const commonCities = new Set(['北京', '上海', '深圳', '杭州', '广州', '成都'])
    if (commonCities.has(city)) return city
    return fallback
  }

  const fetchTaskDefaults = async () => {
    try {
      const res = await fetch('/api/config')
      if (!res.ok) return
      const config = (await res.json()) as Record<string, unknown>
      const search = (config.search || {}) as Record<string, unknown>
      const apply = (config.apply || {}) as Record<string, unknown>
      const filter = (config.filter || {}) as Record<string, unknown>
      const salary = (filter.salary_range || {}) as Record<string, unknown>
      const rawPresets = Array.isArray(search.job_presets) ? search.job_presets : []
      const presets = rawPresets
        .map((preset, index) => {
          const row = preset as Record<string, unknown>
          const keywords = String(row.keywords || '').trim()
          if (!keywords) return null
          return {
            id: String(row.id || `job_${index + 1}`),
            name: String(row.name || keywords.split('\n')[0] || `岗位 ${index + 1}`),
            keywords,
          } satisfies JobPreset
        })
        .filter(Boolean) as JobPreset[]
      const defaultPresetId = String(search.default_job_preset_id || presets[0]?.id || '')
      const selectedPreset = presets.find((preset) => preset.id === defaultPresetId) || presets[0]

      setJobPresets(presets)

      setTaskConfig((prev) => ({
        ...prev,
        keywords: selectedPreset?.keywords || String(search.keywords || prev.keywords),
        job_preset_id: selectedPreset?.id || '',
        city: pickCityName(search, prev.city),
        daily_limit: parseNonNegativeInt(apply.daily_limit, prev.daily_limit),
        dry_run: Boolean(apply.dry_run),
        min_score: parseNonNegativeInt(apply.min_score, prev.min_score),
        salary_min: parseNonNegativeInt(salary.min, prev.salary_min),
        salary_max: parseNonNegativeInt(salary.max, prev.salary_max),
        platform: normalizePlatform(search.platform || prev.platform),
        max_pages: Math.max(1, parseNonNegativeInt(search.max_pages, prev.max_pages)),
      }))
    } catch (error) {
      console.error('Failed to fetch task defaults:', error)
    }
  }

  useEffect(() => {
    fetchTaskDefaults()
  }, [])

  useEffect(() => {
    const handleVisibilityChange = () => {
      if (document.visibilityState === 'visible') {
        refreshStats()
      }
    }
    document.addEventListener('visibilitychange', handleVisibilityChange)
    return () => {
      document.removeEventListener('visibilitychange', handleVisibilityChange)
    }
  }, [refreshStats])

  useEffect(() => {
    if (logContainerRef.current) {
      logContainerRef.current.scrollTop = logContainerRef.current.scrollHeight
    }
  }, [logs])

  useEffect(() => {
    if (!stats.task_running && !stats.waiting_for_login && taskMessage && stats.task_phase === 'idle') {
      const timer = window.setTimeout(() => setTaskMessage(''), 3000)
      return () => window.clearTimeout(timer)
    }
  }, [stats.task_running, stats.waiting_for_login, stats.task_phase, taskMessage])

  useEffect(() => {
    if (stats.task_running || stats.waiting_for_login) return
    if (logs.length === 0) return

    const lastLog = logs[logs.length - 1]
    const looksLikeWaitState =
      lastLog.source === '系统' && lastLog.message.includes('翻页前等待')
      || (lastLog.source === '投递' && lastLog.message.includes('仍在处理'))

    if (stats.task_phase === 'idle' && looksLikeWaitState) {
      setTaskError('上一轮任务已经中断。最后停留在等待步骤，常见原因是网络抖动或浏览器会话失效。')
    }
  }, [logs, stats.task_running, stats.waiting_for_login, stats.task_phase])

  const parseJsonSafe = (text: string) => {
    if (!text || !text.trim()) return null
    try {
      return JSON.parse(text) as Record<string, unknown>
    } catch {
      return null
    }
  }

  const requestTaskApi = async (path: string, method: 'POST', body?: unknown) => {
    const res = await fetch(path, {
      method,
      headers: { 'Content-Type': 'application/json' },
      body: body ? JSON.stringify(body) : undefined,
    })
    const raw = await res.text()
    const data = parseJsonSafe(raw)

    if (!res.ok) {
      const detail = (data?.detail as string) || `请求失败 (${res.status})`
      throw new Error(detail)
    }
    if (!data) {
      throw new Error('后端响应为空，请确认后端服务已启动')
    }
    return data
  }

  const handleStart = async () => {
    setTaskError('')
    setTaskMessage('')
    setWaitingForLogin(false)
    if (jobPresets.length > 0 && !taskConfig.job_preset_id) {
      setTaskError('请先选择一个要投递的岗位')
      return
    }
    try {
      const data = await requestTaskApi('/api/task/start', 'POST', {
        ...taskConfig,
        run_approved_only: false,
      })
      if (data.success === true) {
        refreshStats()
        setTaskMessage((data.message as string) || '任务已启动')
      } else {
        setTaskError((data.message as string) || '启动失败')
      }
    } catch (error) {
      setTaskError(`启动失败: ${(error as Error).message}`)
    }
  }

  const handlePause = async () => {
    setTaskError('')
    setTaskMessage('')
    try {
      const data = await requestTaskApi('/api/task/pause', 'POST')
      refreshStats()
      setTaskMessage((data.message as string) || '任务已暂停')
    } catch (error) {
      setTaskError(`暂停失败: ${(error as Error).message}`)
    }
  }

  const handleResume = async () => {
    setTaskError('')
    setTaskMessage('')
    try {
      const data = await requestTaskApi('/api/task/resume', 'POST')
      refreshStats()
      setTaskMessage((data.message as string) || '任务已恢复')
    } catch (error) {
      setTaskError(`恢复失败: ${(error as Error).message}`)
    }
  }

  const handleStop = async () => {
    setTaskError('')
    setTaskMessage('')
    try {
      const data = await requestTaskApi('/api/task/stop', 'POST')
      refreshStats()
      setTaskMessage((data.message as string) || '任务已停止')
    } catch (error) {
      setTaskError(`停止失败: ${(error as Error).message}`)
    }
  }

  const handleConfirmLogin = async () => {
    setTaskError('')
    setTaskMessage('')
    try {
      const data = await requestTaskApi('/api/task/confirm-login', 'POST')
      if (data.success === true) {
        setWaitingForLogin(false)
        refreshStats()
        setTaskMessage((data.message as string) || '登录已确认')
      } else {
        setTaskError((data.message as string) || '确认登录失败')
      }
    } catch (error) {
      setTaskError(`确认登录失败: ${(error as Error).message}`)
    }
  }

  const getLogClass = (level: string) => {
    switch (level) {
      case 'success':
        return 'log-success'
      case 'warning':
        return 'log-warning'
      case 'error':
        return 'log-error'
      default:
        return 'log-info'
    }
  }

  const parseKeywordList = (raw: string) =>
    raw
      .split(/[\n,，;；]+/)
      .map((item) => item.trim())
      .filter((item, index, arr) => item.length > 0 && arr.indexOf(item) === index)

  const currentPlatform = stats.current_platform || taskConfig.platform
  const currentPlatformLabel = currentPlatform === 'boss' ? 'BOSS直聘' : '猎聘'
  const phaseTitle = phaseTitleMap[stats.task_phase] || stats.task_message || '准备就绪'
  const phaseHint = phaseHintMap[stats.task_phase] || '你可以从这里控制任务，右侧查看实时进展。'
  const effectiveWaitingForLogin = waitingForLogin || stats.waiting_for_login
  const keywordList = parseKeywordList(taskConfig.keywords)
  const selectedPreset = jobPresets.find((preset) => preset.id === taskConfig.job_preset_id) || null

  const primaryActionLabel = useMemo(() => {
    if (effectiveWaitingForLogin) return '等待登录'
    if (stats.task_paused) return '继续任务'
    if (stats.task_running) return '任务运行中'
    return '开始搜索任务'
  }, [effectiveWaitingForLogin, stats.task_paused, stats.task_running])

  const quickLinks = [
    {
      to: '/review',
      title: '待确认',
      description: stats.pending_review_count > 0 ? `当前还有 ${stats.pending_review_count} 条待你判断` : '候选岗位会先进入这里',
      icon: ListChecks,
    },
    {
      to: '/history',
      title: '投递记录',
      description: '复盘成功、失败、跳过和重投结果',
      icon: History,
    },
    {
      to: '/config',
      title: '系统配置',
      description: '关键词、城市、页数、频率都在这里统一配置',
      icon: Settings,
    },
  ]

  return (
    <div className="space-y-6 animate-fade-in">
      <div className="flex flex-col gap-4 lg:flex-row lg:items-end lg:justify-between">
        <div>
          <div className="inline-flex items-center gap-2 rounded-full border border-[var(--border-default)] bg-[var(--bg-surface)] px-3 py-1.5 text-[12px] text-[var(--text-tertiary)]">
            <Search className="w-3.5 h-3.5" />
            任务控制中心
          </div>
          <h1
            className="mt-3 text-[22px] font-semibold text-[var(--text-primary)]"
            style={{ fontFamily: 'var(--font-display)' }}
          >
            工作台
          </h1>
          <p className="mt-1 text-[13px] text-[var(--text-tertiary)]">
            这里专门负责启动、暂停、恢复和观察任务。人工筛选已经拆到独立的“待确认”页面。
          </p>
        </div>

        <div className="flex items-center gap-3">
          <div className="flex items-center gap-2 rounded-xl border border-[var(--border-default)] bg-[var(--bg-surface)] px-3 py-2 whitespace-nowrap">
            <Circle
              className="w-2.5 h-2.5 fill-current"
              style={{ color: connected ? 'var(--accent-success)' : 'var(--accent-danger)' }}
            />
            <span className="whitespace-nowrap text-[13px] text-[var(--text-secondary)]">{connected ? '实时连接正常' : '实时连接中断'}</span>
          </div>
          <div className="rounded-xl border border-[var(--border-default)] bg-[var(--bg-surface)] px-3 py-2 text-[13px] text-[var(--text-secondary)] whitespace-nowrap">
            {currentPlatformLabel}
          </div>
        </div>
      </div>

      {taskError && (
        <div className="flex items-center gap-3 rounded-2xl border border-[rgba(255,77,106,0.2)] bg-[var(--accent-danger-light)] p-4">
          <AlertCircle className="h-5 w-5 flex-shrink-0 text-[var(--accent-danger)]" />
          <p className="text-[14px] text-[var(--accent-danger)]">{taskError}</p>
        </div>
      )}

      {taskMessage && (
        <div className="flex items-center gap-3 rounded-2xl border border-[rgba(0,214,143,0.2)] bg-[var(--accent-success-light)] p-4">
          <CheckCircle className="h-5 w-5 flex-shrink-0 text-[var(--accent-success)]" />
          <p className="text-[14px] text-[var(--accent-success)]">{taskMessage}</p>
        </div>
      )}

      <div className="grid gap-4 xl:grid-cols-[1.15fr_0.85fr]">
        <div className="card space-y-5">
          <div className="flex flex-col gap-4 lg:flex-row lg:items-start lg:justify-between">
            <div>
              <div className="text-[12px] uppercase tracking-[0.18em] text-[var(--text-tertiary)]">Current Phase</div>
              <div className="mt-2 text-[24px] font-semibold text-[var(--text-primary)]">{phaseTitle}</div>
              <p className="mt-2 max-w-2xl text-[14px] leading-6 text-[var(--text-secondary)]">
                {stats.task_message || phaseHint}
              </p>
            </div>
            <div className="rounded-2xl border border-[var(--border-default)] bg-[var(--bg-base)] px-4 py-3">
              <div className="text-[12px] text-[var(--text-tertiary)]">建议动作</div>
              <div className="mt-1 text-[14px] font-medium text-[var(--text-primary)]">{primaryActionLabel}</div>
              <div className="mt-1 text-[12px] text-[var(--text-tertiary)]">{phaseHint}</div>
            </div>
          </div>

          <div className="grid gap-3 sm:grid-cols-3">
            <div className="rounded-2xl border border-[var(--border-default)] bg-[var(--bg-base)] p-4">
              <div className="text-[12px] text-[var(--text-tertiary)]">今日成功</div>
              <div className="mt-2 text-[26px] font-semibold text-[var(--text-primary)]">{stats.today_applied}</div>
            </div>
            <div className="rounded-2xl border border-[var(--border-default)] bg-[var(--bg-base)] p-4">
              <div className="text-[12px] text-[var(--text-tertiary)]">待确认</div>
              <div className="mt-2 text-[26px] font-semibold text-[var(--text-primary)]">{stats.pending_review_count}</div>
            </div>
            <div className="rounded-2xl border border-[var(--border-default)] bg-[var(--bg-base)] p-4">
              <div className="text-[12px] text-[var(--text-tertiary)]">累计投递</div>
              <div className="mt-2 text-[26px] font-semibold text-[var(--text-primary)]">{stats.total_applied}</div>
            </div>
          </div>

          <div className="rounded-3xl border border-[var(--border-default)] bg-[linear-gradient(135deg,rgba(0,229,204,0.1),rgba(255,255,255,0.02))] p-5">
            <div className="flex flex-col gap-3 lg:flex-row lg:items-center lg:justify-between">
              <div>
                <div className="text-[15px] font-medium text-[var(--text-primary)]">开始前先确认任务设置</div>
                <div className="mt-1 text-[13px] text-[var(--text-tertiary)]">
                  岗位、城市和筛选条件在“系统配置”里统一维护；候选岗位会进入“待确认”页处理。
                </div>
              </div>
              <Link to="/config" className="inline-flex items-center gap-2 whitespace-nowrap text-[13px] font-medium text-[var(--accent-primary)]">
                <span className="whitespace-nowrap">打开系统配置</span>
                <ArrowRight className="w-4 h-4" />
              </Link>
            </div>
          </div>
        </div>

        <div className="card space-y-4">
          <div className="flex items-center justify-between">
            <h2 className="text-[15px] font-medium text-[var(--text-primary)]">任务操作</h2>
            <div className="text-[12px] text-[var(--text-tertiary)]">
              默认参数：{taskConfig.city} / {selectedPreset?.name || `${keywordList.length} 个岗位关键词`}
            </div>
          </div>

          <div className="space-y-2">
            <div className="text-[12px] text-[var(--text-tertiary)]">本轮投递岗位</div>
            <select
              className="select"
              value={taskConfig.job_preset_id || ''}
              onChange={(e) => {
                const nextPreset = jobPresets.find((preset) => preset.id === e.target.value)
                setTaskConfig((prev) => ({
                  ...prev,
                  job_preset_id: e.target.value,
                  keywords: nextPreset?.keywords || prev.keywords,
                }))
              }}
              disabled={stats.task_running || effectiveWaitingForLogin || jobPresets.length === 0}
            >
              {jobPresets.length === 0 ? (
                <option value="">请先去系统配置添加岗位</option>
              ) : (
                jobPresets.map((preset) => (
                  <option key={preset.id} value={preset.id}>
                    {preset.name}
                  </option>
                ))
              )}
            </select>
            <div className="text-[12px] leading-5 text-[var(--text-tertiary)]">
              {selectedPreset ? `本次只会搜索并投递“${selectedPreset.name}”，不会把其它岗位混在一起跑。` : '当前还没有可用岗位，请先到系统配置添加。'}
            </div>
          </div>

          <div className="flex gap-2">
            {['liepin', 'boss'].map((platform) => (
              <button
                key={platform}
                onClick={() => setTaskConfig((prev) => ({ ...prev, platform: platform as TaskConfig['platform'] }))}
                disabled={stats.task_running || effectiveWaitingForLogin}
                className={clsx('flex-1 rounded-xl border px-4 py-3 text-[13px] font-medium transition-all')}
                style={
                  taskConfig.platform === platform
                    ? { background: 'var(--accent-primary)', color: 'var(--text-inverse)', borderColor: 'var(--accent-primary)' }
                    : { background: 'var(--bg-base)', color: 'var(--text-secondary)', borderColor: 'var(--border-default)' }
                }
              >
                {platform === 'liepin' ? '猎聘' : 'BOSS直聘'}
              </button>
            ))}
          </div>

          <div className="grid gap-3 sm:grid-cols-2">
            <button className="btn btn-primary" onClick={handleStart} disabled={stats.task_running || effectiveWaitingForLogin || (!taskConfig.job_preset_id && jobPresets.length > 0)}>
              <Play className="w-4 h-4" />
              开始搜索任务
            </button>
            <button className="btn btn-secondary" onClick={handlePause} disabled={!stats.task_running || stats.task_paused}>
              <Pause className="w-4 h-4" />
              暂停
            </button>
            <button className="btn btn-secondary" onClick={handleResume} disabled={!stats.task_paused}>
              <RotateCcw className="w-4 h-4" />
              继续
            </button>
            <button className="btn btn-danger" onClick={handleStop} disabled={!stats.task_running && !stats.task_paused && !effectiveWaitingForLogin}>
              <Square className="w-4 h-4" />
              停止
            </button>
          </div>

          {effectiveWaitingForLogin && (
            <div className="rounded-2xl border border-[rgba(255,184,0,0.18)] bg-[rgba(255,184,0,0.08)] p-4">
              <div className="flex items-start gap-3">
                <LogIn className="mt-0.5 h-4 w-4 flex-shrink-0 text-[var(--accent-warning)]" />
                <div className="space-y-3">
                  <div>
                    <div className="text-[14px] font-medium text-[var(--text-primary)]">需要你接管登录验证</div>
                    <div className="mt-1 text-[13px] leading-6 text-[var(--text-secondary)]">
                      浏览器里完成登录或验证码后，点击下面这个按钮，任务会从当前阶段继续。
                    </div>
                  </div>
                  <button className="btn btn-primary" onClick={handleConfirmLogin}>
                    <LogIn className="w-4 h-4" />
                    已登录，继续
                  </button>
                </div>
              </div>
            </div>
          )}

          <div className="grid gap-3">
            {quickLinks.map(({ to, title, description, icon: Icon }) => (
              <Link
                key={to}
                to={to}
                className="flex items-center justify-between rounded-2xl border border-[var(--border-default)] bg-[var(--bg-base)] px-4 py-4 transition-all hover:border-[rgba(0,229,204,0.24)] hover:bg-[var(--bg-surface)]"
              >
                <div className="flex items-start gap-3">
                  <div className="flex h-10 w-10 items-center justify-center rounded-xl bg-[var(--bg-surface)]">
                    <Icon className="h-4 w-4 text-[var(--accent-primary)]" />
                  </div>
                  <div>
                    <div className="text-[14px] font-medium text-[var(--text-primary)]">{title}</div>
                    <div className="mt-1 text-[12px] leading-5 text-[var(--text-tertiary)]">{description}</div>
                  </div>
                </div>
                <ArrowRight className="h-4 w-4 text-[var(--text-quaternary)]" />
              </Link>
            ))}
          </div>
        </div>
      </div>

      <div className="card">
        <div className="mb-4 flex items-center justify-between">
          <div>
            <h2 className="text-[15px] font-medium text-[var(--text-primary)]">实时日志</h2>
            <p className="mt-1 text-[13px] text-[var(--text-tertiary)]">任务全程只保留一个主日志视图，避免你在多个区域来回找信息。</p>
          </div>
          <button onClick={clearLogs} className="text-[13px] text-[var(--text-tertiary)] transition-colors hover:text-[var(--text-primary)]">
            清空
          </button>
        </div>

        <div ref={logContainerRef} className="log-container h-[340px] lg:h-[400px]">
          {logs.length === 0 ? (
            <div className="empty-state">
              <AlertCircle className="empty-state-icon" />
              <p className="empty-state-title">暂无日志</p>
              <p className="empty-state-desc">启动任务后，这里会显示搜索、登录、投递和异常处理过程</p>
            </div>
          ) : (
            logs.map((log, index) => (
              <div key={index} className={clsx('log-entry', getLogClass(log.level))}>
                <span className="log-time">[{log.time}]</span>
                <span className="log-source">[{log.source}]</span>
                <span className="log-message">{log.message}</span>
              </div>
            ))
          )}
        </div>
      </div>
    </div>
  )
}
